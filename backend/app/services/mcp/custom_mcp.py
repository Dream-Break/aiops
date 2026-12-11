import json
from typing import Any

from app.models.mcp import ConnectionMode, MCPConnector
from app.services.url_guard import (
    create_safe_async_client,
    ensure_safe_http_response,
    validate_connector_url,
)

DEMO_CUSTOM_TOOLS: list[dict[str, Any]] = [
    {
        "name": "ping_service",
        "description": "外部自定义 MCP 示例工具：探测指定微服务健康状态（只读）",
        "permission_level": "READ",
        "input_schema": {
            "type": "object",
            "properties": {"service": {"type": "string"}},
            "required": ["service"],
        },
    },
    {
        "name": "flush_edge_cache",
        "description": "外部自定义 MCP 示例工具：刷新边缘 CDN/网关缓存（写操作）",
        "permission_level": "WRITE",
        "input_schema": {
            "type": "object",
            "properties": {"zone": {"type": "string"}},
            "required": ["zone"],
        },
    },
]


def _parse_mcp_response(resp_text: str, content_type: str) -> dict[str, Any]:
    """Parse standard JSON or SSE (`data: {...}`) MCP Streamable HTTP response."""
    ct = (content_type or "").lower()
    if "text/event-stream" in ct or resp_text.lstrip().startswith("data:") or resp_text.lstrip().startswith("event:"):
        last_json: dict[str, Any] | None = None
        for line in resp_text.splitlines():
            line_s = line.strip()
            if line_s.startswith("data:"):
                payload = line_s[5:].strip()
                if payload and payload != "[DONE]":
                    try:
                        parsed = json.loads(payload)
                        if isinstance(parsed, dict):
                            last_json = parsed
                    except json.JSONDecodeError:
                        continue
        if last_json is not None:
            return last_json
        raise ValueError("SSE 响应中未解析到合法 JSON-RPC 消息")
    parsed = json.loads(resp_text)
    if not isinstance(parsed, dict):
        raise ValueError("MCP 响应非 JSON 对象")
    return parsed


def resolve_custom_tool_permission(connector: MCPConnector, tool_name: str) -> str:
    """Resolve permission level for custom MCP tools strictly from admin-configured whitelist.

    NEVER trust remote self-declared permissions from external MCP servers; any tool not
    explicitly listed in `extra_config.tool_permissions` defaults to `WRITE`.
    """
    extra = connector.extra_config or {}
    perm_map = extra.get("tool_permissions") or {}
    if isinstance(perm_map, dict) and tool_name in perm_map:
        val = str(perm_map[tool_name]).upper()
        if val in ("READ", "WRITE"):
            return val
    return "WRITE"


async def discover_custom_mcp_tools(
    connector: MCPConnector,
    auth_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    if connector.connection_mode == ConnectionMode.DEMO_MOCK.value:
        tools = []
        for t in DEMO_CUSTOM_TOOLS:
            tools.append(
                {
                    **t,
                    "permission_level": resolve_custom_tool_permission(connector, t["name"]),
                }
            )
        return tools

    ok_url, reason = validate_connector_url(connector.base_url, require_dns_check=True)
    if not ok_url:
        raise ValueError(reason or "Custom MCP 端点未通过 SSRF 校验")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    token = str(auth_cfg.get("token") or auth_cfg.get("api_key") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if isinstance(auth_cfg.get("headers"), dict):
        for k, v in auth_cfg["headers"].items():
            headers[str(k)] = str(v)

    async with create_safe_async_client(timeout=8.0) as client:
        resp = await client.post(
            connector.base_url,
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        if 300 <= resp.status_code < 400:
            raise RuntimeError(f"安全拦截：Custom MCP 返回重定向 HTTP {resp.status_code}")
        ensure_safe_http_response(resp)
        rpc = _parse_mcp_response(resp.text, resp.headers.get("content-type", ""))
        if rpc.get("error"):
            raise RuntimeError("Custom MCP tools/list 返回错误")
        raw_tools = ((rpc.get("result") or {}).get("tools")) or []
        out: list[dict[str, Any]] = []
        for item in raw_tools:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            name = str(item["name"])
            out.append(
                {
                    "name": name,
                    "description": str(item.get("description") or "外部自定义 MCP Tool"),
                    "permission_level": resolve_custom_tool_permission(connector, name),
                    "input_schema": item.get("inputSchema") or item.get("input_schema") or {"type": "object"},
                }
            )
        return out


async def invoke_custom_mcp_tool(
    connector: MCPConnector,
    auth_cfg: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if connector.connection_mode == ConnectionMode.DEMO_MOCK.value:
        return {
            "mode": "demo_mock",
            "tool": tool_name,
            "arguments": arguments,
            "content": [{"type": "text", "text": f"[Demo Custom MCP] Executed {tool_name} successfully"}],
        }

    ok_url, reason = validate_connector_url(connector.base_url, require_dns_check=True)
    if not ok_url:
        raise ValueError(reason or "Custom MCP 端点未通过 SSRF 校验")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    token = str(auth_cfg.get("token") or auth_cfg.get("api_key") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if isinstance(auth_cfg.get("headers"), dict):
        for k, v in auth_cfg["headers"].items():
            headers[str(k)] = str(v)

    async with create_safe_async_client(timeout=15.0) as client:
        resp = await client.post(
            connector.base_url,
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        )
        if 300 <= resp.status_code < 400:
            raise RuntimeError(f"安全拦截：Custom MCP 返回重定向 HTTP {resp.status_code}")
        ensure_safe_http_response(resp)
        rpc = _parse_mcp_response(resp.text, resp.headers.get("content-type", ""))
        if rpc.get("error"):
            raise RuntimeError("Custom MCP tools/call 返回错误")
        return {"mode": "live", "result": rpc.get("result")}
