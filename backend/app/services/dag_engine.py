import json
import math
import re
from collections import defaultdict, deque
from typing import Any

from fastapi import HTTPException, status

ALLOWED_NODE_TYPES = {"SCRIPT_NODE", "APPROVAL_NODE", "BRANCH_NODE", "MCP_ACTION_NODE"}
TEMPLATE_EXPR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
SET_OUTPUT_RE = re.compile(r"^::set-output\s+name=([a-zA-Z_][a-zA-Z0-9_]*)::(.*)$")


def validate_dag_definition(dag_def: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Validate DAG nodes, edges, and acyclicity via Kahn's topological sort."""
    nodes = dag_def.get("nodes") or []
    edges = dag_def.get("edges") or []
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="DAG 定义格式错误：nodes 与 edges 必须为数组")

    if len(nodes) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="DAG 编排至少需要包含 1 个节点")

    node_map: dict[str, dict[str, Any]] = {}
    for n in nodes:
        nid = str(n.get("id") or "").strip()
        ntype = str(n.get("type") or "").strip()
        if not nid:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="DAG 节点缺少 id")
        if nid in node_map:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"DAG 节点 id 重复：{nid}")
        if ntype not in ALLOWED_NODE_TYPES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"不支持的 DAG 节点类型：{ntype}（允许：{', '.join(sorted(ALLOWED_NODE_TYPES))}）",
            )
        node_map[nid] = n

    indegree: dict[str, int] = {nid: 0 for nid in node_map}
    adj: dict[str, list[str]] = defaultdict(list)

    for e in edges:
        src = str(e.get("source") or "").strip()
        tgt = str(e.get("target") or "").strip()
        if src not in node_map or tgt not in node_map:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"DAG 连线引用了不存在的节点：{src} -> {tgt}",
            )
        if src == tgt:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"DAG 禁止节点自环：{src}")
        adj[src].append(tgt)
        indegree[tgt] += 1

    queue = deque([nid for nid, deg in indegree.items() if deg == 0])
    topo_order: list[str] = []
    while queue:
        curr = queue.popleft()
        topo_order.append(curr)
        for nxt in adj[curr]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) != len(node_map):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="DAG 拓扑校验失败：检测到循环依赖（环路），请修正节点连线",
        )

    return nodes, edges, topo_order


def compute_canary_batches(host_ids: list[str], batches_spec: list[Any] | None) -> list[list[str]]:
    """Deterministically partition host_ids into canary batches (e.g., [1, '50%', '100%'])."""
    ordered = list(dict.fromkeys(str(h) for h in host_ids if h))
    if not ordered:
        return []
    if not batches_spec:
        return [ordered]

    total = len(ordered)
    batches: list[list[str]] = []
    cursor = 0

    for spec in batches_spec:
        if cursor >= total:
            break
        if isinstance(spec, str) and spec.strip().endswith("%"):
            try:
                pct = float(spec.strip()[:-1])
            except ValueError:
                continue
            pct = max(1.0, min(100.0, pct))
            cumulative_target = min(total, max(1, math.ceil(total * (pct / 100.0))))
            take = cumulative_target - cursor
            if take <= 0:
                continue
        else:
            try:
                count = int(spec)
            except (TypeError, ValueError):
                continue
            if count <= 0:
                continue
            take = min(count, total - cursor)

        chunk = ordered[cursor : cursor + take]
        if chunk:
            batches.append(chunk)
            cursor += len(chunk)

    if cursor < total:
        batches.append(ordered[cursor:])
    return batches or [ordered]


def extract_outputs_from_stdout(stdout: str) -> dict[str, Any]:
    """Parse `::set-output name=k::v` lines or a trailing JSON object from stdout."""
    outputs: dict[str, Any] = {}
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    for ln in lines:
        m = SET_OUTPUT_RE.match(ln)
        if m:
            outputs[m.group(1)] = m.group(2).strip()
    if lines:
        last = lines[-1]
        if last.startswith("{") and last.endswith("}"):
            try:
                parsed = json.loads(last)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        outputs[str(k)] = v
            except Exception:
                pass
    return outputs


def _lookup_path(context: dict[str, Any], path: str) -> Any:
    curr: Any = context
    for part in path.split("."):
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        else:
            return None
    return curr


def resolve_template_value(value: Any, context: dict[str, Any]) -> Any:
    """Resolve `{{steps.<node_id>.outputs.<key>}}` and `{{inputs.<key>}}` expressions."""
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            expr = match.group(1)
            resolved = _lookup_path(context, expr)
            return "" if resolved is None else str(resolved)
        return TEMPLATE_EXPR_RE.sub(_repl, value)
    if isinstance(value, dict):
        return {k: resolve_template_value(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_template_value(v, context) for v in value]
    return value


def evaluate_branch_condition(data: dict[str, Any], context: dict[str, Any]) -> bool:
    """Safe, eval-free conditional evaluator for BRANCH_NODE."""
    source_node = str(data.get("source_node_id") or "").strip()
    field = str(data.get("field") or "exit_code").strip()
    operator = str(data.get("operator") or "eq").strip().lower()
    expected = data.get("expected", "0")

    step_ctx = (context.get("steps") or {}).get(source_node) or {}
    if field == "exit_code":
        actual = step_ctx.get("exit_code")
    elif field == "stdout":
        actual = step_ctx.get("stdout", "")
    elif field.startswith("outputs."):
        key = field.split(".", 1)[1]
        actual = (step_ctx.get("outputs") or {}).get(key)
    else:
        actual = (step_ctx.get("outputs") or {}).get(field, step_ctx.get(field))

    actual_str = "" if actual is None else str(actual).strip()
    expected_str = "" if expected is None else str(expected).strip()

    if operator in ("eq", "=="):
        return actual_str == expected_str
    if operator in ("neq", "!="):
        return actual_str != expected_str
    if operator == "contains":
        return expected_str in actual_str
    if operator == "not_contains":
        return expected_str not in actual_str
    if operator in ("gt", ">"):
        try:
            return float(actual_str) > float(expected_str)
        except ValueError:
            return False
    if operator in ("lt", "<"):
        try:
            return float(actual_str) < float(expected_str)
        except ValueError:
            return False
    return False
