import hashlib
import posixpath
import re
import shlex
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class CommandRule:
    rule_id: str
    level: str  # BLOCK | CONFIRM
    languages: tuple[str, ...]  # empty means all languages
    pattern: re.Pattern[str]
    title: str
    reason: str


# Protected critical root & top-level Linux system paths for rm analysis
_CRITICAL_RM_EXACT_RE = re.compile(
    r"^(/+\*?|"
    r"/(etc|var|usr|bin|sbin|lib|lib64|boot|dev|proc|sys|root|home)(/\*?)?)$"
)
_SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")


RULES: tuple[CommandRule, ...] = (
    # ==================== BLOCK LEVEL (HARD DENY) ====================
    CommandRule(
        rule_id="BLK_MKFS",
        level="BLOCK",
        languages=("bash", "python"),
        pattern=re.compile(r"\b(mkfs(\.[a-z0-9]+)?|mke2fs)\b", re.IGNORECASE),
        title="禁止格式化磁盘分区 (mkfs)",
        reason="磁盘格式化会永久清空块设备数据，属于 BLOCK 级禁用高危指令。",
    ),
    CommandRule(
        rule_id="BLK_DD_DISK",
        level="BLOCK",
        languages=("bash", "python"),
        pattern=re.compile(r"\bdd\b[^\n]*\bof=/dev/(sd[a-z]|vd[a-z]|hd[a-z]|xvd[a-z]|nvme\d+n\d+)", re.IGNORECASE),
        title="禁止使用 dd 直接覆写裸磁盘设备",
        reason="向块设备直接写入原始字节会破坏分区表与文件系统，属于 BLOCK 级禁用指令。",
    ),
    CommandRule(
        rule_id="BLK_DISK_WIPE",
        level="BLOCK",
        languages=("bash", "python"),
        pattern=re.compile(r"(\bwipefs\b|\bshred\b[^\n]*/dev/|>\s*/dev/(sd[a-z]|vd[a-z]|nvme\d+n\d+))", re.IGNORECASE),
        title="禁止擦除或重定向破坏裸磁盘设备",
        reason="直接擦除块设备签名或覆写磁盘会导致严重数据丢失事故。",
    ),
    CommandRule(
        rule_id="BLK_FORK_BOMB",
        level="BLOCK",
        languages=("bash",),
        pattern=re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        title="检测到 Fork 炸弹恶意模式",
        reason="无限递归创建进程将瞬间耗尽主机进程表与 CPU 资源导致宕机。",
    ),
    CommandRule(
        rule_id="BLK_CHMOD_ROOT",
        level="BLOCK",
        languages=("bash", "python"),
        pattern=re.compile(r"\bchmod\b[^\n]*(?:-[a-zA-Z]*R|--recursive)[^\n]*\s+/(?=$|\s|;|&|\|)", re.IGNORECASE),
        title="禁止对根目录递归修改权限 (chmod -R /)",
        reason="递归改写根目录权限会破坏 SSH、sudo 与系统守护进程安全上下文。",
    ),
    CommandRule(
        rule_id="BLK_WIN_FORMAT",
        level="BLOCK",
        languages=("powershell", "bat"),
        pattern=re.compile(r"(\bformat\s+[a-z]:|\bFormat-Volume\b|\bClear-Disk\b)", re.IGNORECASE),
        title="禁止格式化或清空 Windows 磁盘卷",
        reason="格式化/清空磁盘将造成业务与系统盘永久数据丢失，引擎强制熔断。",
    ),
    CommandRule(
        rule_id="BLK_WIN_WIPE_SYS",
        level="BLOCK",
        languages=("powershell", "bat"),
        pattern=re.compile(
            r"((?:Remove-Item|\bri\b)[^\n]*['\"]?[cC]:\\(\*|Windows|System32|NTDS)?['\"]?[^\n]*-Recurse|"
            r"(?:Remove-Item|\bri\b)[^\n]*-Recurse[^\n]*['\"]?[cC]:\\(\*|Windows|System32|NTDS)?['\"]?|"
            r"\b(rd|rmdir)\s+/s[^\n]*[cC]:\\|\bdel\s+/[fFsSqQ\s]+[^\n]*[cC]:\\(Windows|System32|\*))",
            re.IGNORECASE,
        ),
        title="禁止递归删除 Windows 系统盘或域控关键目录",
        reason="清空 C:\\ 或 Windows/System32/NTDS 会导致操作系统及 AD 域彻底瘫痪。",
    ),
    # ==================== CONFIRM LEVEL (HIGH RISK WARNING) ====================
    CommandRule(
        rule_id="CFM_REBOOT_SHUTDOWN",
        level="CONFIRM",
        languages=(),
        pattern=re.compile(
            r"\b(reboot|shutdown|poweroff|halt|init\s+[06]|Restart-Computer|Stop-Computer)\b",
            re.IGNORECASE,
        ),
        title="涉及主机重启或关机指令",
        reason="执行后将触发目标服务器中断重启，必须由评审人确认业务容灾与变更窗口。",
    ),
    CommandRule(
        rule_id="CFM_DB_DESTRUCTIVE",
        level="CONFIRM",
        languages=(),
        pattern=re.compile(r"\b(DROP\s+(TABLE|DATABASE|SCHEMA)|TRUNCATE\s+TABLE)\b", re.IGNORECASE),
        title="涉及数据库删表/删库/清空表语句",
        reason="可能导致核心业务数据不可逆丢失，须核对备份策略与回滚方案。",
    ),
    CommandRule(
        rule_id="CFM_FIREWALL_FLUSH",
        level="CONFIRM",
        languages=("bash", "python"),
        pattern=re.compile(
            r"(\biptables\b[^\n]*\s-F\b|\bufw\s+disable\b|\bnft\s+flush\b|\bfirewall-cmd\b[^\n]*--panic-on)",
            re.IGNORECASE,
        ),
        title="涉及清空或关闭主机防火墙策略",
        reason="可能导致管理通道断联或暴露内网高危端口，需人工重点审核。",
    ),
    CommandRule(
        rule_id="CFM_SERVICE_STOP",
        level="CONFIRM",
        languages=(),
        pattern=re.compile(
            r"(\bsystemctl\s+(stop|disable|mask)\b|\bservice\s+\S+\s+stop\b|\bStop-Service\b)",
            re.IGNORECASE,
        ),
        title="涉及停止或禁用系统/业务服务",
        reason="停止运行中服务可能引发业务中断，请确认已配置服务恢复与回滚脚本。",
    ),
    CommandRule(
        rule_id="CFM_CHMOD_777",
        level="CONFIRM",
        languages=("bash", "python"),
        pattern=re.compile(r"\bchmod\b[^\n]*\b0?777\b", re.IGNORECASE),
        title="涉及设置 777 过宽文件权限",
        reason="全员读写执行权限违反最小权限安全基线，易被提权利用。",
    ),
    CommandRule(
        rule_id="CFM_CURL_PIPE_SHELL",
        level="CONFIRM",
        languages=("bash", "powershell"),
        pattern=re.compile(
            r"(\b(curl|wget)\b[^\n|]+\|\s*(sudo\s+)?(ba|z)?sh\b|Invoke-Expression|iex\s*\(\s*\(New-Object)",
            re.IGNORECASE,
        ),
        title="涉及远程下载并直接管道执行脚本",
        reason="远程动态拉取代码执行无法受脚本哈希与版本治理约束，存在供应链投毒风险。",
    ),
    CommandRule(
        rule_id="CFM_USER_PRIVILEGE",
        level="CONFIRM",
        languages=(),
        pattern=re.compile(r"(\buserdel\b|\bpasswd\s+root\b|\bRemove-LocalUser\b)", re.IGNORECASE),
        title="涉及删除系统账号或修改 root 凭据",
        reason="账号变更可能影响运维通道可用性，须核验影响范围。",
    ),
)


def compute_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def compute_version_sha256(content: str, rollback_content: str | None = None) -> str:
    """Unified SHA-256 covering BOTH main script content and rollback script content."""
    payload = f"MAIN:\n{content}\n---ROLLBACK---\n{rollback_content or ''}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_comment_line(stripped: str, language: str) -> bool:
    if not stripped:
        return True
    if language in ("bash", "python", "powershell") and stripped.startswith("#"):
        return True
    if language == "bat" and (stripped.upper().startswith("REM ") or stripped.startswith("::")):
        return True
    return False


def _detect_dangerous_rm(line: str) -> bool:
    """Token-aware detector for rm targeting root or critical system directories.

    Catches split flags (rm -r -f /), long flags (rm --recursive --force /),
    wildcard subpaths (rm -rf /etc/*, /var/*, /usr/*), sudo prefixes, and chained commands.
    """
    for segment in _SHELL_SPLIT_RE.split(line):
        seg = segment.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg, comments=True)
        except ValueError:
            tokens = seg.split()
        if not tokens:
            continue

        # Strip leading wrappers like sudo / env / nice / nohup / timeout / exec / ionice
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok in ("sudo", "nohup", "command", "builtin", "env", "nice", "exec", "timeout", "ionice"):
                idx += 1
                while idx < len(tokens) and (
                    tokens[idx].startswith("-") or (tok == "timeout" and tokens[idx].rstrip("smhd").isdigit())
                ):
                    idx += 1
                continue
            break

        if idx >= len(tokens):
            continue
        cmd = tokens[idx]
        if cmd not in ("rm", "/bin/rm", "/usr/bin/rm"):
            continue

        args = tokens[idx + 1 :]
        has_recursive = False
        has_force = False
        has_no_preserve_root = False
        paths: list[str] = []
        end_of_opts = False

        for arg in args:
            if not end_of_opts and arg == "--":
                end_of_opts = True
                continue
            if not end_of_opts and arg.startswith("--"):
                if arg == "--recursive":
                    has_recursive = True
                elif arg == "--force":
                    has_force = True
                elif arg == "--no-preserve-root":
                    has_no_preserve_root = True
            elif not end_of_opts and arg.startswith("-") and len(arg) > 1:
                flags = arg[1:]
                if "r" in flags or "R" in flags:
                    has_recursive = True
                if "f" in flags:
                    has_force = True
            else:
                paths.append(arg)

        if has_no_preserve_root:
            return True

        if has_recursive:
            for p in paths:
                raw_p = re.sub(r"/{2,}", "/", p.strip().strip("'\""))
                if raw_p.startswith("/"):
                    has_glob_star = raw_p.endswith("/*")
                    base_p = raw_p[:-2] if has_glob_star and len(raw_p) > 2 else raw_p
                    norm_p = posixpath.normpath(base_p)
                    normalized = f"{norm_p}/*" if has_glob_star and norm_p != "/" else norm_p
                else:
                    normalized = raw_p
                if _CRITICAL_RM_EXACT_RE.match(normalized):
                    return True
                # Also block `rm -rf /etc/*` or `rm -r -f /var/*` with trailing slash/glob variants
                if has_force and normalized in ("/*", "/."):
                    return True
    return False


def _iter_logical_lines(content: str, lang: str) -> list[tuple[int, str]]:
    """Join bash backslash line continuations while preserving starting line numbers."""
    raw_lines = content.splitlines()
    if lang != "bash":
        return [(idx + 1, ln) for idx, ln in enumerate(raw_lines)]

    merged: list[tuple[int, str]] = []
    buf: list[str] = []
    start_no = 1
    for idx, ln in enumerate(raw_lines, start=1):
        if not buf:
            start_no = idx
        stripped_r = ln.rstrip()
        if stripped_r.endswith("\\") and not stripped_r.endswith("\\\\") and not ln.lstrip().startswith("#"):
            buf.append(stripped_r[:-1])
        else:
            buf.append(ln)
            merged.append((start_no, " ".join(part.strip() for part in buf if part.strip()) if len(buf) > 1 else buf[0]))
            buf.clear()
    if buf:
        merged.append((start_no, " ".join(part.strip() for part in buf if part.strip())))
    return merged


def _scan_single_target(content: str, lang: str, target: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for line_no, raw_line in _iter_logical_lines(content, lang):
        stripped = raw_line.strip()
        if _is_comment_line(stripped, lang):
            continue

        if lang in ("bash", "python") and _detect_dangerous_rm(stripped):
            findings.append(
                {
                    "rule_id": "BLK_RM_ROOT",
                    "level": "BLOCK",
                    "target": target,
                    "line_no": line_no,
                    "snippet": stripped[:200],
                    "title": "禁止递归删除根目录或核心系统目录",
                    "reason": "检测到针对 / 或 /etc、/var、/usr 等系统关键目录的递归删除（含拆分参数/通配符变体），引擎硬拦截禁止放行。",
                }
            )

        for rule in RULES:
            if rule.languages and lang not in rule.languages:
                continue
            if rule.pattern.search(stripped):
                findings.append(
                    {
                        "rule_id": rule.rule_id,
                        "level": rule.level,
                        "target": target,
                        "line_no": line_no,
                        "snippet": stripped[:200],
                        "title": rule.title,
                        "reason": rule.reason,
                    }
                )
    return findings


def scan_script_content(
    content: str,
    language: str = "bash",
    rollback_content: str | None = None,
) -> dict[str, Any]:
    """Deterministic static high-risk scanner covering BOTH main script and rollback script."""
    lang = (language or "bash").lower()
    findings = _scan_single_target(content or "", lang, target="main")
    if rollback_content and rollback_content.strip():
        findings.extend(_scan_single_target(rollback_content, lang, target="rollback"))

    block_count = sum(1 for f in findings if f["level"] == "BLOCK")
    confirm_count = sum(1 for f in findings if f["level"] == "CONFIRM")
    has_block = block_count > 0
    has_confirm = confirm_count > 0
    highest_level = "BLOCK" if has_block else ("CONFIRM" if has_confirm else "SAFE")

    return {
        "passed": not has_block,
        "has_block": has_block,
        "has_confirm": has_confirm,
        "highest_level": highest_level,
        "block_count": block_count,
        "confirm_count": confirm_count,
        "findings": findings,
        "scanned_at": datetime.now(timezone.utc).isoformat(),
    }
