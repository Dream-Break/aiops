import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any

import asyncssh

from app.core.redis import get_redis
from app.services.command_guard import scan_script_content
from app.services.copilot_tools import sanitize_for_llm
from app.services.executor import ResolvedCredential, SSHExecutor, TargetHost

_local_terminal_tickets: dict[str, tuple[float, dict[str, Any]]] = {}

PASSWORD_PROMPT_RE = re.compile(r"(?i)(password|passphrase|pin|verification code)\s*[:：]\s*$")


async def issue_terminal_ticket(
    *,
    host_id: str,
    user_id: str,
    username: str,
    role: str = "operator",
    client_ip: str | None,
    confirm_prd_access: bool,
) -> str:
    now = time.time()
    for k in [tk for tk, (exp, _) in _local_terminal_tickets.items() if exp < now]:
        _local_terminal_tickets.pop(k, None)
    ticket = secrets.token_urlsafe(32)
    payload = {
        "host_id": host_id,
        "user_id": user_id,
        "username": username,
        "role": role,
        "client_ip": client_ip,
        "confirm_prd_access": confirm_prd_access,
    }
    try:
        r = get_redis()
        await r.setex(f"terminal:ticket:{ticket}", 60, json.dumps(payload))
    except Exception:
        _local_terminal_tickets[ticket] = (now + 60, payload)
    return ticket


async def consume_terminal_ticket(ticket: str, expected_host_id: str) -> dict[str, Any] | None:
    if not ticket:
        return None
    raw: str | None = None
    try:
        r = get_redis()
        key = f"terminal:ticket:{ticket}"
        if hasattr(r, "getdel"):
            raw = await r.getdel(key)
        else:
            raw = await r.get(key)
            if raw:
                await r.delete(key)
    except Exception:
        raw = None

    if not raw:
        item = _local_terminal_tickets.pop(ticket, None)
        if item and item[0] >= time.time():
            raw = json.dumps(item[1])

    if not raw:
        return None
    try:
        data = json.loads(raw)
        if data.get("host_id") != expected_host_id:
            return None
        return data
    except Exception:
        return None


@asynccontextmanager
async def open_ssh_pty(
    target: TargetHost,
    cred: ResolvedCredential,
    cols: int = 120,
    rows: int = 36,
):
    """Open an interactive AsyncSSH PTY shell process."""
    ssh_exec = SSHExecutor(connect_timeout_sec=10)
    connect_kwargs = ssh_exec._build_connect_kwargs(target, cred)
    async with asyncssh.connect(**connect_kwargs) as conn:
        proc = await conn.create_process(
            term_type="xterm-256color",
            term_size=(max(20, min(cols, 400)), max(10, min(rows, 160))),
            encoding="utf-8",
            errors="replace",
        )
        try:
            yield proc
        finally:
            try:
                proc.close()
            except Exception:
                pass


def inspect_terminal_command(raw_cmd: str) -> dict[str, Any]:
    """Sanitize and scan a single terminal command line against command_guard rules."""
    cleaned = raw_cmd.strip()
    safe_cmd = str(sanitize_for_llm(cleaned))
    if not cleaned:
        return {"empty": True, "safe_cmd": "", "blocked": False, "confirm": False, "findings": []}
    scan = scan_script_content(cleaned, "bash")
    return {
        "empty": False,
        "safe_cmd": safe_cmd[:500],
        "blocked": bool(scan["has_block"]),
        "confirm": bool(scan["has_confirm"]),
        "findings": scan["findings"],
    }


class TerminalLineTracker:
    """Stateful line buffer tracking visible terminal input while avoiding password capture."""

    def __init__(self) -> None:
        self._buf: list[str] = []
        self._suppress_capture: bool = False
        self._in_escape: bool = False
        self._in_osc: bool = False

    def observe_output(self, chunk: str) -> None:
        if not chunk:
            return
        tail = chunk[-120:].strip()
        if PASSWORD_PROMPT_RE.search(tail):
            self._suppress_capture = True

    def feed_input(self, data: str) -> list[tuple[str, str, bool]]:
        """Process raw terminal input string and emit list of (kind, payload, suppress_history).

        kind:
          - 'forward': text slice to forward to remote PTY as-is
          - 'command': complete line typed before newline (caller checks command_guard before sending '\r')
        Note: BLOCK-level command_guard still scans lines even when suppress_history=True so
        forging a 'password:' prompt never bypasses command interception.
        """
        actions: list[tuple[str, str, bool]] = []
        forward_acc: list[str] = []

        def _flush_forward() -> None:
            if forward_acc:
                actions.append(("forward", "".join(forward_acc), False))
                forward_acc.clear()

        for ch in data:
            if self._in_osc:
                forward_acc.append(ch)
                if ch in ("\x07", "\x1b"):
                    self._in_osc = False
                continue

            if self._in_escape:
                forward_acc.append(ch)
                if ch == "]":
                    self._in_escape = False
                    self._in_osc = True
                elif ch not in ("[", "?", ";", ":", "=") and not ("0" <= ch <= "9"):
                    self._in_escape = False
                continue

            if ch == "\x1b":
                self._in_escape = True
                forward_acc.append(ch)
                continue

            if ch in ("\r", "\n"):
                _flush_forward()
                cmd_text = "".join(self._buf)
                suppress = self._suppress_capture
                self._buf.clear()
                self._suppress_capture = False
                actions.append(("command", cmd_text, suppress))
                continue

            if ch in ("\x7f", "\x08"):  # Backspace
                if self._buf:
                    self._buf.pop()
                forward_acc.append(ch)
                continue

            if ch in ("\x03", "\x15"):  # Ctrl+C / Ctrl+U
                self._buf.clear()
                self._suppress_capture = False
                forward_acc.append(ch)
                continue

            if ord(ch) >= 32:
                self._buf.append(ch)
            forward_acc.append(ch)

        _flush_forward()
        return actions
