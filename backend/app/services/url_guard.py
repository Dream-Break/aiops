import ipaddress
import socket
from urllib.parse import urlparse

import httpx

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
}


def _effective_port(parsed) -> int:
    if parsed.port is not None:
        return parsed.port
    return 443 if parsed.scheme.lower() == "https" else 80


def _is_blocked_connector_ip(ip_str: str, *, allow_loopback: bool = False) -> bool:
    """Reject loopback, link-local (cloud metadata), multicast, reserved, and unspecified IPs.

    Enterprise RFC1918 intranet addresses (10/8, 172.16/12, 192.168/16) are permitted for
    internal Zabbix / Prometheus / ELK / GitLab / Jenkins / BMC Discovery integrations.
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    return (
        (ip.is_loopback and not allow_loopback)
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
        or str(ip) == "100.100.100.200"
    )


def validate_connector_url(
    url: str, *, require_dns_check: bool = False, allow_loopback: bool = False
) -> tuple[bool, str | None]:
    """Validate an external connector or Custom MCP endpoint URL against SSRF & credential leaks."""
    raw = (url or "").strip()
    if not raw:
        return False, "连接器地址不能为空"

    try:
        parsed = urlparse(raw)
    except Exception:
        return False, "连接器 URL 格式无效"

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False, "SSRF 防护拦截：仅允许合法的 http:// 或 https:// 协议地址"

    if parsed.username or parsed.password:
        return False, "安全拦截：禁止在 URL 中内嵌用户名或密码明文"

    host_lower = parsed.hostname.lower().rstrip(".")
    loopback_names = {"localhost", "localhost.localdomain"}
    if host_lower in BLOCKED_HOSTNAMES or host_lower.endswith(".localhost"):
        if not (allow_loopback and (host_lower in loopback_names or host_lower.endswith(".localhost"))):
            return False, f"SSRF 防护拦截：禁止访问本地回环或云元数据主机 ({host_lower})"

    try:
        ipaddress.ip_address(host_lower)
        if _is_blocked_connector_ip(host_lower, allow_loopback=allow_loopback):
            return False, f"SSRF 防护拦截：禁止连接回环、链路本地/云元数据或保留 IP ({host_lower})"
        return True, None
    except ValueError:
        pass

    if require_dns_check:
        try:
            infos = socket.getaddrinfo(host_lower, _effective_port(parsed), type=socket.SOCK_STREAM)
            resolved_ips = {info[4][0] for info in infos if info[4]}
            if not resolved_ips or any(_is_blocked_connector_ip(ip, allow_loopback=allow_loopback) for ip in resolved_ips):
                return False, f"SSRF 防护拦截：域名 {host_lower} 解析指向回环或云元数据保留地址"
        except OSError:
            return False, f"SSRF 防护拦截：连接器域名 {host_lower} 无法安全解析"

    return True, None


def validate_external_ui_url(url: str | None) -> tuple[bool, str | None]:
    """Validate optional portal jump-out UI URL (prevent javascript:/data: XSS)."""
    if url is None or not url.strip():
        return True, None
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False, "外部 UI 跳转地址格式无效"
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False, "外部 UI 跳转地址仅允许 http:// 或 https:// 协议"
    if parsed.username or parsed.password:
        return False, "外部 UI 地址禁止包含内嵌凭据"
    return True, None


def create_safe_async_client(timeout: float = 10.0) -> httpx.AsyncClient:
    """Create an httpx AsyncClient that strictly disables redirects to avoid Auth header leakage."""
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False)


def ensure_safe_http_response(resp: httpx.Response) -> None:
    """Reject HTTP 3xx redirects and 4xx/5xx errors without leaking request headers or URLs."""
    if 300 <= resp.status_code < 400:
        raise RuntimeError(
            f"安全拦截：远端接口返回重定向 HTTP {resp.status_code}（已禁用自动重定向以防凭据泄露）"
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"远端接口返回 HTTP {resp.status_code}")
