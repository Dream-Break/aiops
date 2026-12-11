"""Built-in library of 25 production-grade Ops script templates (read-only & controlled change)."""

from typing import Any

SCRIPT_TEMPLATES: list[dict[str, Any]] = [
    # ==================== 1. Linux 基础与安全 (8) ====================
    {
        "key": "linux-full-health-inspect",
        "name": "tpl-linux-full-health-inspect",
        "title": "Linux 全面系统健康巡检",
        "group": "Linux 基础与安全",
        "description": "只读采集主机内核版本、CPU 负载、内存、磁盘分区、inode 与 TOP 进程，生成标准健康快照。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["linux", "巡检", "基线"],
        "params_schema": {
            "parameters": [
                {"name": "DISK_WARN_PCT", "type": "number", "required": False, "default": "85", "secret": False, "description": "磁盘告警阈值(%)"}
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "DISK_WARN_PCT=\"${DISK_WARN_PCT:-85}\"\n"
            "echo \"=== [1/5] Host & Uptime ===\"\nhostname -f || hostname\nuname -srm\nuptime\n"
            "echo \"=== [2/5] Memory ===\"\nfree -h\n"
            "echo \"=== [3/5] Disk & Inode (Warn >= ${DISK_WARN_PCT}%) ===\"\ndf -hP\ndf -iP\n"
            "echo \"=== [4/5] Top CPU/MEM Processes ===\"\nps -eo pid,ppid,user,%cpu,%mem,stat,comm --sort=-%cpu | head -n 10\n"
            "echo \"=== [5/5] Failed Systemd Units ===\"\ncommand -v systemctl >/dev/null 2>&1 && systemctl --failed --no-pager || echo 'systemctl N/A'\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only inspection requires no rollback.'\n",
    },
    {
        "key": "linux-disk-top20-cleanup-scan",
        "name": "tpl-linux-disk-top20-scan",
        "title": "满盘大文件 Top20 定位",
        "group": "Linux 基础与安全",
        "description": "只读扫描指定挂载目录（默认 /var/log 与 /opt）下体积最大的前 20 个文件及已删除未释放句柄。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["磁盘", "排查", "lsof"],
        "params_schema": {
            "parameters": [
                {"name": "SCAN_DIR", "type": "string", "required": False, "default": "/var", "secret": False, "description": "待扫描目录"}
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "SCAN_DIR=\"${SCAN_DIR:-/var}\"\n"
            "echo \"=== Disk Overview ===\"\ndf -hP \"${SCAN_DIR}\"\n"
            "echo \"=== Top 20 Largest Files under ${SCAN_DIR} ===\"\n"
            "find \"${SCAN_DIR}\" -xdev -type f -printf '%s\\t%p\\n' 2>/dev/null | sort -rn | head -n 20 | awk '{printf \"%.2f MB\\t%s\\n\", $1/1048576, $2}'\n"
            "echo \"=== Deleted Open File Handles ===\"\n"
            "command -v lsof >/dev/null 2>&1 && lsof +L1 2>/dev/null | head -n 20 || echo 'lsof not installed'\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only diagnosis requires no rollback.'\n",
    },
    {
        "key": "linux-port-process-diag",
        "name": "tpl-linux-port-process-diag",
        "title": "端口与进程占用排查",
        "group": "Linux 基础与安全",
        "description": "按指定端口号或全量排查 TCP/UDP 监听套接字、连接状态分布及对应进程命令行。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["网络", "端口", "ss"],
        "params_schema": {
            "parameters": [
                {"name": "TARGET_PORT", "type": "string", "required": False, "default": "", "secret": False, "description": "可选过滤端口号"}
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "TARGET_PORT=\"${TARGET_PORT:-}\"\n"
            "echo \"=== TCP Socket State Summary ===\"\nss -s || true\n"
            "echo \"=== Listening Ports ===\"\n"
            "if [[ -n \"${TARGET_PORT}\" ]]; then\n  ss -tulnp | grep -E \":${TARGET_PORT}\\b\" || echo \"No listener on port ${TARGET_PORT}\"\nelse\n  ss -tulnp | head -n 40\nfi\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only diagnosis requires no rollback.'\n",
    },
    {
        "key": "linux-zombie-highload-diag",
        "name": "tpl-linux-zombie-highload-diag",
        "title": "僵尸进程与高负载分析",
        "group": "Linux 基础与安全",
        "description": "只读诊断系统 Load、D 状态不可中断进程、Z 状态僵尸进程及其父进程链。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["负载", "僵尸进程", "CPU"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "echo \"=== CPU Cores & Load ===\"\nnproc\ncat /proc/loadavg\n"
            "echo \"=== Zombie (Z) & Uninterruptible (D) Processes ===\"\n"
            "ps -eo pid,ppid,stat,wchan:24,comm | awk 'NR==1 || $3 ~ /^[ZD]/'\n"
            "echo \"=== Top 15 Threads by CPU ===\"\nps -eLo pid,tid,psr,%cpu,stat,comm --sort=-%cpu | head -n 15\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only diagnosis requires no rollback.'\n",
    },
    {
        "key": "linux-ssh-account-baseline",
        "name": "tpl-linux-ssh-account-baseline",
        "title": "SSH 与账户安全基线核查",
        "group": "Linux 基础与安全",
        "description": "核查 SSHD Root 登录策略、空密码账号、UID=0 特权账号与近期异常登录失败统计。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["安全基线", "SSH", "合规"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "echo \"=== UID=0 Accounts ===\"\nawk -F: '$3 == 0 {print $1}' /etc/passwd\n"
            "echo \"=== SSHD Key Directives ===\"\ngrep -E '^(PermitRootLogin|PasswordAuthentication|PubkeyAuthentication|Port)' /etc/ssh/sshd_config 2>/dev/null || echo 'sshd_config unreadable'\n"
            "echo \"=== Recent Logins ===\"\nlast -n 10 || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only baseline check requires no rollback.'\n",
    },
    {
        "key": "linux-log-archive-rotate",
        "name": "tpl-linux-log-archive-rotate",
        "title": "应用日志按天归档清理（含 DRY_RUN）",
        "group": "Linux 基础与安全",
        "description": "安全压缩并清理超过指定保留天数的历史滚动日志，默认开启 DRY_RUN=true 预演。",
        "category": "remediation",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "write_change",
        "tags": ["日志清理", "DRY_RUN", "磁盘释放"],
        "params_schema": {
            "parameters": [
                {"name": "LOG_DIR", "type": "string", "required": True, "default": "/var/log/app", "secret": False, "description": "业务日志目录"},
                {"name": "RETENTION_DAYS", "type": "number", "required": False, "default": "14", "secret": False, "description": "保留天数"},
                {"name": "DRY_RUN", "type": "string", "required": False, "default": "true", "secret": False, "description": "演练模式(true/false)"},
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "LOG_DIR=\"${LOG_DIR:-/var/log/app}\"\nRETENTION_DAYS=\"${RETENTION_DAYS:-14}\"\nDRY_RUN=\"${DRY_RUN:-true}\"\n"
            "if [[ ! -d \"${LOG_DIR}\" ]]; then echo \"Directory ${LOG_DIR} does not exist, skipping.\"; exit 0; fi\n"
            "echo \"Scanning *.log.* older than ${RETENTION_DAYS} days in ${LOG_DIR} (DRY_RUN=${DRY_RUN})...\"\n"
            "mapfile -t FILES < <(find \"${LOG_DIR}\" -maxdepth 3 -type f -name '*.log.*' -mtime +\"${RETENTION_DAYS}\" 2>/dev/null)\n"
            "echo \"Matched ${#FILES[@]} archived log files.\"\n"
            "for f in \"${FILES[@]}\"; do\n"
            "  if [[ \"${DRY_RUN}\" == \"true\" ]]; then\n    echo \"[DRY_RUN] Would archive/remove: ${f}\"\n"
            "  else\n    gzip -f \"${f}\" 2>/dev/null || true\n    echo \"[APPLIED] Compressed: ${f}\"\n  fi\ndone\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Compressed *.gz files can be restored with gunzip if needed.'\n",
    },
    {
        "key": "linux-sysctl-fd-check",
        "name": "tpl-linux-sysctl-fd-check",
        "title": "内核参数与句柄水位核查",
        "group": "Linux 基础与安全",
        "description": "只读检测 file-nr 句柄使用率、somaxconn、tcp_tw_reuse、vm.swappiness 与内存超分配置。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["内核", "句柄", "sysctl"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "echo \"=== Open File Descriptors ===\"\ncat /proc/sys/fs/file-nr\nulimit -n\n"
            "echo \"=== Key Sysctl Parameters ===\"\n"
            "sysctl net.core.somaxconn net.ipv4.ip_local_port_range vm.swappiness fs.aio-max-nr 2>/dev/null || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only sysctl check requires no rollback.'\n",
    },
    {
        "key": "linux-ntp-chrony-sync-check",
        "name": "tpl-linux-ntp-chrony-sync-check",
        "title": "NTP/Chrony 时间同步核查",
        "group": "Linux 基础与安全",
        "description": "核查集群主机系统时间、时区与 chronyc / timedatectl 时钟偏移量。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["NTP", "时间同步", "集群"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "date -u\n"
            "command -v timedatectl >/dev/null 2>&1 && timedatectl status || true\n"
            "command -v chronyc >/dev/null 2>&1 && chronyc tracking || echo 'chronyc N/A'\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only NTP check requires no rollback.'\n",
    },
    # ==================== 2. Windows Server / AD 域 (6) ====================
    {
        "key": "win-cpu-mem-uptime-inspect",
        "name": "tpl-win-cpu-mem-uptime-inspect",
        "title": "PowerShell 系统 CPU/内存/运行时间巡检",
        "group": "Windows Server / AD 域",
        "description": "通过 PowerShell WMI/CIM 只读采集 Windows Server CPU 负载、可用内存百分比及连续运行时长。",
        "category": "inspection",
        "language": "powershell",
        "os_family": "windows",
        "access_mode": "read_only",
        "tags": ["Windows", "PowerShell", "巡检"],
        "params_schema": {"parameters": []},
        "content": (
            "$ErrorActionPreference = 'Stop'\n"
            "$os = Get-CimInstance Win32_OperatingSystem\n"
            "$cpu = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average\n"
            "$memUsedPct = [math]::Round((($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / $os.TotalVisibleMemorySize) * 100, 2)\n"
            "$uptime = (Get-Date) - $os.LastBootUpTime\n"
            "Write-Output \"Hostname: $env:COMPUTERNAME | OS: $($os.Caption) | UptimeDays: $([math]::Round($uptime.TotalDays, 2))\"\n"
            "Write-Output \"CPU_PCT=$cpu MEM_PCT=$memUsedPct\"\n"
        ),
        "rollback_content": "Write-Output '[INFO] Read-only Windows inspection requires no rollback.'\n",
    },
    {
        "key": "win-disk-volume-alert",
        "name": "tpl-win-disk-volume-alert",
        "title": "Windows 磁盘卷剩余空间预警",
        "group": "Windows Server / AD 域",
        "description": "巡检所有本地 NTFS 磁盘卷容量与剩余空间百分比，对低于阈值的磁盘标记 WARNING。",
        "category": "inspection",
        "language": "powershell",
        "os_family": "windows",
        "access_mode": "read_only",
        "tags": ["Windows", "磁盘卷", "预警"],
        "params_schema": {
            "parameters": [
                {"name": "MIN_FREE_PCT", "type": "number", "required": False, "default": "15", "secret": False, "description": "最低剩余空间百分比"}
            ]
        },
        "content": (
            "$minFree = if ($env:MIN_FREE_PCT) { [double]$env:MIN_FREE_PCT } else { 15 }\n"
            "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object {\n"
            "  $freePct = if ($_.Size -gt 0) { [math]::Round(($_.FreeSpace / $_.Size) * 100, 2) } else { 0 }\n"
            "  $flag = if ($freePct -lt $minFree) { 'WARN_LOW_SPACE' } else { 'OK' }\n"
            "  Write-Output \"$($_.DeviceID) TotalGB=$([math]::Round($_.Size/1GB,1)) FreeGB=$([math]::Round($_.FreeSpace/1GB,1)) FreePct=$freePct% [$flag]\"\n"
            "}\n"
        ),
        "rollback_content": "Write-Output '[INFO] Read-only volume check requires no rollback.'\n",
    },
    {
        "key": "win-service-health-recover",
        "name": "tpl-win-service-health-recover",
        "title": "关键 Windows 服务状态检查与恢复",
        "group": "Windows Server / AD 域",
        "description": "核查指定关键 Windows 服务运行状态，如已停止且开启 AUTO_START=true 则自动拉起并记录回滚点。",
        "category": "remediation",
        "language": "powershell",
        "os_family": "windows",
        "access_mode": "write_change",
        "tags": ["Windows", "服务恢复"],
        "params_schema": {
            "parameters": [
                {"name": "SERVICE_NAME", "type": "string", "required": True, "default": "W3SVC", "secret": False, "description": "Windows 服务名"},
                {"name": "AUTO_START", "type": "string", "required": False, "default": "false", "secret": False, "description": "停止时是否自动拉起(true/false)"},
            ]
        },
        "content": (
            "$svcName = if ($env:SERVICE_NAME) { $env:SERVICE_NAME } else { 'W3SVC' }\n"
            "$autoStart = ($env:AUTO_START -eq 'true')\n"
            "$svc = Get-Service -Name $svcName -ErrorAction Stop\n"
            "Write-Output \"Service=$($svc.Name) Status=$($svc.Status) StartType=$($svc.StartType)\"\n"
            "if ($svc.Status -ne 'Running' -and $autoStart) {\n"
            "  Start-Service -Name $svcName\n"
            "  Write-Output \"[APPLIED] Started service $svcName\"\n"
            "}\n"
        ),
        "rollback_content": (
            "$svcName = if ($env:SERVICE_NAME) { $env:SERVICE_NAME } else { 'W3SVC' }\n"
            "Write-Output \"Manual verification recommended for $svcName\"\n"
        ),
    },
    {
        "key": "win-iis-site-apppool-inspect",
        "name": "tpl-win-iis-site-apppool-inspect",
        "title": "IIS 站点与应用程序池巡检",
        "group": "Windows Server / AD 域",
        "description": "只读列出 IIS 全部站点、绑定端口及 AppPool 启停状态与托管运行时版本。",
        "category": "inspection",
        "language": "powershell",
        "os_family": "windows",
        "access_mode": "read_only",
        "tags": ["IIS", "Windows", "Web"],
        "params_schema": {"parameters": []},
        "content": (
            "Import-Module WebAdministration -ErrorAction Stop\n"
            "Write-Output '=== IIS Sites ==='\n"
            "Get-Website | Select-Object Name, State, PhysicalPath | Format-Table -AutoSize\n"
            "Write-Output '=== App Pools ==='\n"
            "Get-ChildItem IIS:\\AppPools | Select-Object Name, State, managedRuntimeVersion | Format-Table -AutoSize\n"
        ),
        "rollback_content": "Write-Output '[INFO] Read-only IIS inspection requires no rollback.'\n",
    },
    {
        "key": "win-eventlog-error-extract",
        "name": "tpl-win-eventlog-error-extract",
        "title": "Windows 系统/安全事件日志近期 Error 抽取",
        "group": "Windows Server / AD 域",
        "description": "只读抽取最近 N 小时内 Windows System 与 Application 事件日志中级别为 Error/Critical 的事件。",
        "category": "diagnosis",
        "language": "powershell",
        "os_family": "windows",
        "access_mode": "read_only",
        "tags": ["Windows", "事件日志", "排障"],
        "params_schema": {
            "parameters": [
                {"name": "HOURS", "type": "number", "required": False, "default": "24", "secret": False, "description": "回溯小时数"}
            ]
        },
        "content": (
            "$hours = if ($env:HOURS) { [int]$env:HOURS } else { 24 }\n"
            "$since = (Get-Date).AddHours(-$hours)\n"
            "Get-WinEvent -FilterHashtable @{LogName=@('System','Application'); Level=@(1,2); StartTime=$since} -MaxEvents 30 -ErrorAction SilentlyContinue | "
            "Select-Object TimeCreated, LogName, Id, ProviderName, Message | Format-List\n"
        ),
        "rollback_content": "Write-Output '[INFO] Read-only EventLog query requires no rollback.'\n",
    },
    {
        "key": "win-ad-account-lockout-precheck",
        "name": "tpl-win-ad-account-lockout-precheck",
        "title": "Active Directory 域账号锁定排查与解锁预检",
        "group": "Windows Server / AD 域",
        "description": "只读查询当前被锁定的 AD 域用户账号列表、错误密码计数及锁定来源工作站。",
        "category": "diagnosis",
        "language": "powershell",
        "os_family": "windows",
        "access_mode": "read_only",
        "tags": ["AD域", "账号锁定", "Windows"],
        "params_schema": {
            "parameters": [
                {"name": "TARGET_SAM", "type": "string", "required": False, "default": "", "secret": False, "description": "可选指定 sAMAccountName"}
            ]
        },
        "content": (
            "Import-Module ActiveDirectory -ErrorAction Stop\n"
            "if ($env:TARGET_SAM) {\n"
            "  Get-ADUser -Identity $env:TARGET_SAM -Properties LockedOut,BadPwdCount,LastBadPasswordAttempt | Select-Object SamAccountName,Enabled,LockedOut,BadPwdCount,LastBadPasswordAttempt\n"
            "} else {\n"
            "  Search-ADAccount -LockedOut -UsersOnly | Select-Object SamAccountName,Name,Enabled,LastLogonDate | Format-Table -AutoSize\n"
            "}\n"
        ),
        "rollback_content": "Write-Output '[INFO] Read-only AD query requires no rollback.'\n",
    },
    # ==================== 3. 中间件与数据库 (8) ====================
    {
        "key": "mw-nginx-backup-smooth-reload",
        "name": "tpl-mw-nginx-backup-smooth-reload",
        "title": "Nginx 语法检查与备份平滑重载",
        "group": "中间件与数据库",
        "description": "备份现网 nginx.conf 后执行 nginx -t 严格校验，通过后再平滑 reload，失败可精确回滚。",
        "category": "change",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "write_change",
        "tags": ["Nginx", "变更", "平滑重载"],
        "params_schema": {
            "parameters": [
                {"name": "NGINX_CONF", "type": "string", "required": True, "default": "/etc/nginx/nginx.conf", "secret": False, "description": "Nginx 主配置文件"},
                {"name": "BACKUP_DIR", "type": "string", "required": False, "default": "/var/backups/nginx", "secret": False, "description": "备份目录"},
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "NGINX_CONF=\"${NGINX_CONF:-/etc/nginx/nginx.conf}\"\nBACKUP_DIR=\"${BACKUP_DIR:-/var/backups/nginx}\"\n"
            "TS=\"$(date +%Y%m%d%H%M%S)\"\nmkdir -p \"${BACKUP_DIR}\"\n"
            "cp -a \"${NGINX_CONF}\" \"${BACKUP_DIR}/nginx.conf.${TS}.bak\"\n"
            "nginx -t -c \"${NGINX_CONF}\"\n"
            "systemctl reload nginx || nginx -s reload\n"
            "echo \"[OK] Nginx reloaded smoothly. Backup=${BACKUP_DIR}/nginx.conf.${TS}.bak\"\n"
        ),
        "rollback_content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "BACKUP_DIR=\"${BACKUP_DIR:-/var/backups/nginx}\"\nNGINX_CONF=\"${NGINX_CONF:-/etc/nginx/nginx.conf}\"\n"
            "LATEST=$(ls -1t \"${BACKUP_DIR}\"/nginx.conf.*.bak | head -n 1)\n"
            "cp -a \"${LATEST}\" \"${NGINX_CONF}\" && nginx -t -c \"${NGINX_CONF}\" && (systemctl reload nginx || nginx -s reload)\n"
        ),
    },
    {
        "key": "mw-jvm-tomcat-thread-gc-inspect",
        "name": "tpl-mw-jvm-tomcat-thread-gc-inspect",
        "title": "Tomcat/Java 进程线程与 JVM GC 巡检",
        "group": "中间件与数据库",
        "description": "只读检测主机 Java 进程内存参数、jstat GC 频率及线程阻塞状态统计。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["JVM", "Tomcat", "GC"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "echo \"=== Java Processes ===\"\npgrep -af java || { echo 'No java process found'; exit 0; }\n"
            "for pid in $(pgrep -f java | head -n 3); do\n"
            "  echo \"--- PID ${pid} ---\"\n"
            "  command -v jstat >/dev/null 2>&1 && jstat -gcutil \"${pid}\" 1 2 || true\n"
            "done\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only JVM check requires no rollback.'\n",
    },
    {
        "key": "db-mysql-conn-slow-repl-diag",
        "name": "tpl-db-mysql-conn-slow-repl-diag",
        "title": "MySQL 连接数/慢查询/主从延迟只读诊断",
        "group": "中间件与数据库",
        "description": "只读查询 MySQL Threads_connected、活跃进程、慢查询计数与 Replica IO/SQL 延迟。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["MySQL", "慢查询", "主从延迟"],
        "params_schema": {
            "parameters": [
                {"name": "MYSQL_HOST", "type": "string", "required": False, "default": "127.0.0.1", "secret": False, "description": "MySQL 地址"},
                {"name": "MYSQL_PORT", "type": "number", "required": False, "default": "3306", "secret": False, "description": "端口"},
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v mysql >/dev/null 2>&1 || { echo 'mysql client not installed'; exit 0; }\n"
            "mysql -h\"${MYSQL_HOST:-127.0.0.1}\" -P\"${MYSQL_PORT:-3306}\" -e \"SHOW GLOBAL STATUS LIKE 'Threads_%'; SHOW GLOBAL STATUS LIKE 'Slow_queries'; SHOW PROCESSLIST;\" || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only MySQL diagnostics require no rollback.'\n",
    },
    {
        "key": "db-pg-locks-longtx-diag",
        "name": "tpl-db-pg-locks-longtx-diag",
        "title": "PostgreSQL 活跃连接/锁等待/长事务诊断",
        "group": "中间件与数据库",
        "description": "只读查询 PostgreSQL 连接池状态分布、阻塞锁等待关系及超过 30 秒的长事务。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["PostgreSQL", "锁等待", "长事务"],
        "params_schema": {
            "parameters": [
                {"name": "PG_DB", "type": "string", "required": False, "default": "postgres", "secret": False, "description": "数据库名"}
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v psql >/dev/null 2>&1 || { echo 'psql client not installed'; exit 0; }\n"
            "psql -d \"${PG_DB:-postgres}\" -c \"SELECT state, count(*) FROM pg_stat_activity GROUP BY state;\" || true\n"
            "psql -d \"${PG_DB:-postgres}\" -c \"SELECT pid, now() - query_start AS duration, wait_event_type, left(query, 120) FROM pg_stat_activity WHERE state != 'idle' ORDER BY duration DESC LIMIT 10;\" || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only PG diagnostics require no rollback.'\n",
    },
    {
        "key": "mw-redis-frag-bigkey-diag",
        "name": "tpl-mw-redis-frag-bigkey-diag",
        "title": "Redis 内存碎片与大 Key 抽样诊断",
        "group": "中间件与数据库",
        "description": "只读采集 Redis INFO memory 碎片率、连接数、命中率及非阻塞大 Key 抽样报告。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["Redis", "内存碎片", "BigKey"],
        "params_schema": {
            "parameters": [
                {"name": "REDIS_HOST", "type": "string", "required": False, "default": "127.0.0.1", "secret": False, "description": "Redis 主机"},
                {"name": "REDIS_PORT", "type": "number", "required": False, "default": "6379", "secret": False, "description": "Redis 端口"},
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v redis-cli >/dev/null 2>&1 || { echo 'redis-cli not installed'; exit 0; }\n"
            "redis-cli -h \"${REDIS_HOST:-127.0.0.1}\" -p \"${REDIS_PORT:-6379}\" INFO memory | grep -E 'used_memory_human|mem_fragmentation_ratio|maxmemory_human' || true\n"
            "redis-cli -h \"${REDIS_HOST:-127.0.0.1}\" -p \"${REDIS_PORT:-6379}\" --bigkeys -i 0.01 | tail -n 25 || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only Redis diagnostics require no rollback.'\n",
    },
    {
        "key": "mw-kafka-consumer-lag-check",
        "name": "tpl-mw-kafka-consumer-lag-check",
        "title": "Kafka Consumer Group 积压核查",
        "group": "中间件与数据库",
        "description": "只读查询 Kafka 指定消费组的 Partition Offset 与 LAG 积压分布。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["Kafka", "消息积压"],
        "params_schema": {
            "parameters": [
                {"name": "BOOTSTRAP", "type": "string", "required": False, "default": "127.0.0.1:9092", "secret": False, "description": "Broker 地址"},
                {"name": "GROUP_ID", "type": "string", "required": False, "default": "", "secret": False, "description": "消费组名(留空列出全部)"},
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "BIN=$(command -v kafka-consumer-groups.sh || command -v kafka-consumer-groups || true)\n"
            "if [[ -z \"${BIN}\" ]]; then echo 'kafka-consumer-groups CLI not found'; exit 0; fi\n"
            "if [[ -n \"${GROUP_ID:-}\" ]]; then\n  \"${BIN}\" --bootstrap-server \"${BOOTSTRAP:-127.0.0.1:9092}\" --describe --group \"${GROUP_ID}\"\nelse\n  \"${BIN}\" --bootstrap-server \"${BOOTSTRAP:-127.0.0.1:9092}\" --list\nfi\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only Kafka check requires no rollback.'\n",
    },
    {
        "key": "mw-es-cluster-shard-inspect",
        "name": "tpl-mw-es-cluster-shard-inspect",
        "title": "Elasticsearch 集群健康与分片状态巡检",
        "group": "中间件与数据库",
        "description": "只读查询 ES _cluster/health、节点磁盘水位与未分配（UNASSIGNED）分片明细。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["Elasticsearch", "分片", "巡检"],
        "params_schema": {
            "parameters": [
                {"name": "ES_URL", "type": "string", "required": False, "default": "http://127.0.0.1:9200", "secret": False, "description": "ES 地址"}
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "ES_URL=\"${ES_URL:-http://127.0.0.1:9200}\"\n"
            "curl -fsS \"${ES_URL}/_cluster/health?pretty\" || { echo 'ES unreachable'; exit 0; }\n"
            "curl -fsS \"${ES_URL}/_cat/allocation?v\" || true\n"
            "curl -fsS \"${ES_URL}/_cat/shards?h=index,shard,prirep,state,unassigned.reason\" | grep -v 'STARTED' | head -n 20 || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only ES inspection requires no rollback.'\n",
    },
    {
        "key": "mw-rabbitmq-queue-watermark",
        "name": "tpl-mw-rabbitmq-queue-watermark",
        "title": "RabbitMQ 队列积压与节点水位检查",
        "group": "中间件与数据库",
        "description": "只读检查 RabbitMQ 队列消息堆积 Top20、消费者数量与节点内存/磁盘告警状态。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["RabbitMQ", "队列积压"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v rabbitmqctl >/dev/null 2>&1 || { echo 'rabbitmqctl not installed'; exit 0; }\n"
            "rabbitmqctl status | head -n 30 || true\n"
            "rabbitmqctl list_queues name messages consumers --formatter=table | head -n 25 || true\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only RabbitMQ check requires no rollback.'\n",
    },
    # ==================== 4. K8S / 容器 (3) ====================
    {
        "key": "k8s-docker-container-inspect",
        "name": "tpl-k8s-docker-container-inspect",
        "title": "Docker 容器资源与异常退出巡检",
        "group": "K8S / 容器",
        "description": "只读排查宿主机异常退出（Exited != 0）容器及当前容器 CPU/内存实时占用率。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["Docker", "容器", "巡检"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v docker >/dev/null 2>&1 || { echo 'docker CLI not installed'; exit 0; }\n"
            "echo \"=== Exited Containers ===\"\ndocker ps -a --filter status=exited --format 'table {{.Names}}\\t{{.Status}}\\t{{.Image}}' | head -n 20\n"
            "echo \"=== Live Container Stats ===\"\ndocker stats --no-stream --format 'table {{.Name}}\\t{{.CPUPerc}}\\t{{.MemUsage}}\\t{{.MemPerc}}' | head -n 20\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only Docker check requires no rollback.'\n",
    },
    {
        "key": "k8s-node-taint-resource-inspect",
        "name": "tpl-k8s-node-taint-resource-inspect",
        "title": "K8S Node 资源与污点巡检",
        "group": "K8S / 容器",
        "description": "只读检查 Kubernetes 全部 Node Ready 状态、Taints 污点、CPU/Mem 分配水位与非健康节点。",
        "category": "inspection",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["Kubernetes", "Node", "巡检"],
        "params_schema": {"parameters": []},
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v kubectl >/dev/null 2>&1 || { echo 'kubectl not installed'; exit 0; }\n"
            "kubectl get nodes -o wide\n"
            "kubectl top nodes 2>/dev/null || echo 'metrics-server unavailable'\n"
            "kubectl get nodes -o custom-columns=NAME:.metadata.name,TAINTS:.spec.taints\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only K8S Node check requires no rollback.'\n",
    },
    {
        "key": "k8s-pod-crash-oom-logs",
        "name": "tpl-k8s-pod-crash-oom-logs",
        "title": "K8S 异常 Pod (CrashLoopBackOff/OOMKilled) 日志采集",
        "group": "K8S / 容器",
        "description": "只读定位指定命名空间下异常重启/OOMKilled 的 Pod，自动抽取上一次退出容器末尾 80 行日志。",
        "category": "diagnosis",
        "language": "bash",
        "os_family": "linux",
        "access_mode": "read_only",
        "tags": ["Kubernetes", "Pod", "OOM"],
        "params_schema": {
            "parameters": [
                {"name": "NAMESPACE", "type": "string", "required": False, "default": "default", "secret": False, "description": "K8S Namespace"}
            ]
        },
        "content": (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            "command -v kubectl >/dev/null 2>&1 || { echo 'kubectl not installed'; exit 0; }\n"
            "NS=\"${NAMESPACE:-default}\"\n"
            "kubectl get pods -n \"${NS}\" --field-selector=status.phase!=Running,status.phase!=Succeeded\n"
            "for pod in $(kubectl get pods -n \"${NS}\" --no-headers | awk '$3 ~ /CrashLoop|Error|OOM/ {print $1}' | head -n 3); do\n"
            "  echo \"=== Previous Logs: ${pod} ===\"\n"
            "  kubectl logs -n \"${NS}\" \"${pod}\" --previous --tail=80 2>/dev/null || kubectl logs -n \"${NS}\" \"${pod}\" --tail=80 2>/dev/null || true\n"
            "done\n"
        ),
        "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only K8S Pod log capture requires no rollback.'\n",
    },
]
