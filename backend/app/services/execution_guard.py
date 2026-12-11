import re
import shlex
from typing import Any

from fastapi import HTTPException, status

from app.models.asset import EnvTag
from app.services.command_guard import compute_sha256, scan_script_content

ENV_PRIORITY = {
    EnvTag.DEV.value: 1,
    EnvTag.TEST.value: 2,
    EnvTag.UAT.value: 3,
    EnvTag.PRD.value: 4,
}

PARAM_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
BAT_UNSAFE_CHARS_RE = re.compile(r'["&|<>\r\n^%]')
SENSITIVE_PARAM_TOKENS = ("secret", "password", "passwd", "token", "api_key", "private_key", "key")


def sanitize_input_params(params: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """Recursively mask sensitive keys before persisting input_params; returns (sanitized, secrets)."""
    secret_values: list[str] = []

    def _walk(obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                kl = str(k).lower()
                if any(tok in kl for tok in SENSITIVE_PARAM_TOKENS) and v is not None and not isinstance(v, (dict, list)):
                    s_val = str(v)
                    if s_val:
                        secret_values.append(s_val)
                    out[k] = "***REDACTED***"
                else:
                    out[k] = _walk(v)
            return out
        if isinstance(obj, list):
            return [_walk(item) for item in obj]
        return obj

    return _walk(params or {}), secret_values


def highest_env_tag(env_tags: list[str]) -> str:
    if not env_tags:
        return EnvTag.DEV.value
    return max(env_tags, key=lambda e: ENV_PRIORITY.get(e, 0))


def redact_secrets(text: str, secret_values: list[str]) -> str:
    if not text or not secret_values:
        return text
    masked = text
    for sec in secret_values:
        if sec and len(sec) >= 2:
            masked = masked.replace(sec, "***REDACTED***")
    return masked


def render_script_with_params(
    *,
    content: str,
    language: str,
    params_schema: dict[str, Any] | None,
    raw_params: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any], list[str]]:
    """Validate params against schema, render script safely, and prepare redacted DB params.

    Returns: (rendered_script, rendered_sha256, sanitized_params_for_db, secret_values)
    """
    schema_list = (params_schema or {}).get("parameters") or []
    schema_by_name = {item["name"]: item for item in schema_list if isinstance(item, dict) and item.get("name")}
    incoming = raw_params or {}

    resolved: dict[str, str] = {}
    sanitized: dict[str, Any] = {}
    secret_values: list[str] = []

    # Validate defined schema parameters
    for meta in schema_list:
        if not isinstance(meta, dict) or not meta.get("name"):
            continue
        pname = str(meta["name"])
        if not PARAM_NAME_RE.match(pname):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"非法参数名：{pname}（仅允许字母/下划线开头的标识符）",
            )

    # Validate defined schema parameters
    for name, meta in schema_by_name.items():
        val = incoming.get(name)
        if val is None or val == "":
            default_val = meta.get("default")
            if default_val is not None and default_val != "":
                val = default_val
            elif meta.get("required"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"缺少必填执行参数：{name}",
                )
            else:
                continue

        str_val = str(val)
        resolved[name] = str_val
        is_secret = bool(meta.get("secret") or meta.get("type") == "secret")
        if is_secret:
            sanitized[name] = "***REDACTED***"
            secret_values.append(str_val)
        else:
            sanitized[name] = str_val

    # Also allow extra caller-provided params with strict identifier validation (e.g. DAG bindings)
    for k, v in incoming.items():
        if k in resolved or v is None:
            continue
        if not PARAM_NAME_RE.match(str(k)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"非法参数名：{k}（仅允许字母/下划线开头的标识符）",
            )
        str_val = str(v)
        resolved[k] = str_val
        if any(tok in k.lower() for tok in ("secret", "password", "token", "key")):
            sanitized[k] = "***REDACTED***"
            secret_values.append(str_val)
        else:
            sanitized[k] = str_val

    rendered_body = content
    # Replace explicit {{PARAM}} template tokens
    for k, v in resolved.items():
        rendered_body = rendered_body.replace(f"{{{{{k}}}}}", v)

    # Prepend safe environment variable assignments so ${PARAM} / $env:PARAM work natively
    header_lines: list[str] = []
    lang = (language or "bash").lower()
    if resolved:
        if lang == "bash":
            for k, v in resolved.items():
                header_lines.append(f"export {k}={shlex.quote(v)}")
        elif lang == "python":
            header_lines.append("import os as _aiops_os")
            for k, v in resolved.items():
                header_lines.append(f"_aiops_os.environ[{k!r}] = {v!r}")
        elif lang == "powershell":
            for k, v in resolved.items():
                escaped = v.replace("'", "''")
                header_lines.append(f"$env:{k} = '{escaped}'")
        elif lang == "bat":
            for k, v in resolved.items():
                if BAT_UNSAFE_CHARS_RE.search(v):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"安全拦截：Windows Bat 参数 {k} 禁止包含控制字符（\" & | < > ^ % 或换行），防止命令注入",
                    )
                header_lines.append(f'set "{k}={v}"')

    if header_lines:
        rendered_script = _inject_header_lines(rendered_body, lang, header_lines)
    else:
        rendered_script = rendered_body

    return rendered_script, compute_sha256(rendered_script), sanitized, secret_values


def _inject_powershell_headers(body: str, header_lines: list[str]) -> str:
    """Insert $env: assignments AFTER leading comments, [CmdletBinding(...)], and param(...) block."""
    lines = body.splitlines()
    n = len(lines)
    i = 0
    in_block_comment = False
    while i < n:
        s = lines[i].strip()
        if in_block_comment:
            if "#>" in s:
                in_block_comment = False
            i += 1
            continue
        if not s or s.startswith("#"):
            i += 1
            continue
        if s.startswith("<#"):
            if "#>" not in s[2:]:
                in_block_comment = True
            i += 1
            continue
        if s.startswith("[") and s.endswith("]"):
            i += 1
            continue
        break

    if i < n and re.match(r"^param\s*\(", lines[i].strip(), re.IGNORECASE):
        depth = 0
        in_sq = False
        in_dq = False
        found_open = False
        while i < n:
            ln = lines[i]
            j = 0
            while j < len(ln):
                ch = ln[j]
                if in_sq:
                    if ch == "'" and j + 1 < len(ln) and ln[j + 1] == "'":
                        j += 2
                        continue
                    if ch == "'":
                        in_sq = False
                elif in_dq:
                    if ch == "`" and j + 1 < len(ln):
                        j += 2
                        continue
                    if ch == '"':
                        in_dq = False
                else:
                    if ch == "#":
                        break
                    if ch == "'":
                        in_sq = True
                    elif ch == '"':
                        in_dq = True
                    elif ch == "(":
                        depth += 1
                        found_open = True
                    elif ch == ")" and found_open:
                        depth -= 1
                        if depth == 0:
                            i += 1
                            return "\n".join([*lines[:i], *header_lines, *lines[i:]])
                j += 1
            i += 1
        return "\n".join([*lines, *header_lines])

    return "\n".join([*lines[:i], *header_lines, *lines[i:]])


def _inject_python_headers(body: str, header_lines: list[str]) -> str:
    """Insert os.environ assignments AFTER shebang, encoding comments, docstring, and __future__ imports."""
    lines = body.splitlines()
    n = len(lines)
    i = 0
    # Skip shebang, comments, and blank lines
    while i < n:
        s = lines[i].strip()
        if not s or s.startswith("#"):
            i += 1
            continue
        break

    # Skip optional module docstring
    if i < n:
        s = lines[i].strip()
        for q in ('"""', "'''"):
            if s.startswith(q):
                if s.count(q) >= 2 and len(s) > len(q) * 2:
                    i += 1
                else:
                    i += 1
                    while i < n and q not in lines[i]:
                        i += 1
                    if i < n:
                        i += 1
                break

    # Skip blank lines, comments, and `from __future__ import ...`
    in_paren = False
    while i < n:
        s = lines[i].strip()
        if in_paren:
            if ")" in s:
                in_paren = False
            i += 1
            continue
        if not s or s.startswith("#"):
            i += 1
            continue
        if s.startswith("from __future__ import"):
            if "(" in s and ")" not in s:
                in_paren = True
            i += 1
            continue
        break

    return "\n".join([*lines[:i], *header_lines, *lines[i:]])


def _inject_header_lines(rendered_body: str, lang: str, header_lines: list[str]) -> str:
    if lang == "powershell":
        return _inject_powershell_headers(rendered_body, header_lines)
    if lang == "python":
        return _inject_python_headers(rendered_body, header_lines)
    lines = rendered_body.splitlines()
    if lines and lines[0].startswith("#!"):
        return "\n".join([lines[0], *header_lines, *lines[1:]])
    return "\n".join([*header_lines, rendered_body])


def scan_rendered_script(rendered_script: str, language: str) -> dict[str, Any]:
    """Post-render secondary command_guard scan (catches parameter-injected dangerous commands)."""
    return scan_script_content(rendered_script, language)
