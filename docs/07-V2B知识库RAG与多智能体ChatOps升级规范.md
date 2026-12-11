# AI 运维自动化与集成平台 —— V2.0-B 知识库 RAG、多智能体、ChatOps 与 BMC/Ivanti 极简接入规范

> **文档定位**：V2.0 商业成品第二轮升级蓝图（对标并超越 WeOpsX OpsPilot + 攻克 BMC Helix / Ivanti 现场极简联调）  
> **前置文档**：[06-V2A商业视觉与运维实战升级规范.md](./06-V2A商业视觉与运维实战升级规范.md)  
> **核心目标**：补齐 **① `pgvector` 企业运维知识库 RAG 与故障复盘反哺闭环**、**② 多场景专项智能体（Agent Studio）**、**③ 飞书/企微/钉钉 ChatOps 卡片协同**、以及 **④ 专为 BMC Helix / Ivanti 现场实施打造的极简扁平 REST 触发 + 自动反查回写引擎**。

---

## 0. 前置顺手收口（V2.0-A 审核遗留的 5 项打磨）

在开发 V2.0-B 新模块前，先顺手完成以下 5 项 10 分钟收口：
1. **SFTP 拉取防软链接绕过**：在 `backend/app/services/file_transfer_service.py` 的 `sftp_fetch_from_host` 中，先执行 `real_path = await sftp.realpath(remote_path)`，再对 `real_path` 二次校验 `is_sensitive_fetch_path(real_path)`，彻底阻断 `ln -s /etc/shadow /tmp/a.log` 类绕过（命中抛 `403`）。
2. **巡检演示种子预置**：在 `seed.py`（`ENABLE_DEMO_SEED=true` 时）幂等预置 **1 条每日巡检定时任务**（绑定已定稿只读巡检脚本 + `target-prd-01`/`target-dev-01`）及 **1 份开箱可预览/可导出 HTML 的《系统健康巡检日报》**，消除 `/schedules` 初始空态。
3. **`/dashboard` 视觉微调**：7 天执行趋势图增大 `grid.bottom` 避免图例与 X 轴日期贴近；左下「主机连通性快照」精简冗余列消除内部横向滚动条。
4. **`/workflows` 官方模板按钮可发现性**：将左侧面板仅图标的模板按钮改为带文字的 `模板` 按钮（与 `/scripts` 的 `模板库 (25+)` 呼应）。

---

## 1. 模块一：企业运维知识库 RAG（启用 PostgreSQL `pgvector`）

我们从 M1 就已选用 `pgvector/pgvector:pg16`，本模块**零新增中间件**即可直接落地企业级 RAG 知识库与故障复盘闭环。

### 1.1 核心能力（新增独立导航 `/knowledge`）
1. **知识库管理（`knowledge_bases`）**：
   - 支持创建多个业务域知识库（如「系统与网络 SOP」「中间件与数据库排障」「ITSM 变更合规规范」），显示文档数、知识切片数、绑定智能体数。
2. **文档入库与自动切片（`knowledge_documents` & `knowledge_chunks`）**：
   - 支持 **上传文件（`.md` / `.txt` / `.pdf` / `.docx`，≤ 10MB）** 或 **在线新建 Markdown 知识文档**；
   - 后端自动解析纯文本（`pypdf` / `python-docx`）并按段落/标题切分为 `~500 字符` 带 `80 字符` overlap 的知识切片；
   - **双模混合检索（纯离线可用 + 接向量模型自动增强）**：
     - 若管理员在模型网关配置了 Embedding 模型，调用 OpenAI 兼容 `/embeddings` 接口写入 `pgvector` 向量列并做「向量余弦相似度 + 中文关键词 BM25/加权」混合检索；
     - 未配置 Embedding 模型时，自动平滑运行在**纯离线中文分词/关键词 + 标题加权检索模式**，确保无外网演示同样精准命中！
3. **在线「检索命中测试」抽屉**：
   - 输入任意排障问题（如 “Nginx 502 upstream timed out 怎么排查”），实时返回 Top-K 命中切片、所属文档、相关度评分与高亮片段。
4. **故障复盘反哺知识库闭环（核心卖点）**：
   - 在 `/ai-copilot` 的 AI 根因诊断回复底部、以及 `/executions` 的 AI 报错归因面板中，新增 **「沉淀为故障复盘知识」** 按钮；
   - 点击生成 `status = PENDING_REVIEW` 的复盘草稿落入知识库待审列表，由管理员/评审员确认发布（`PUBLISHED`）后即刻生效被 AI 检索引用！
5. **开箱预置官方运维 SOP 知识包（Demo 种子）**：
   - 自动预置 1 个知识库 `企业核心运维排障 SOP 知识包`，内含 5 篇高质量生产级文档：
     1. 《Nginx 502/504 Upstream 超时故障排查与安全重载 SOP》
     2. 《Linux /var/log 满盘应急定位与安全清理规范》
     3. 《MySQL / PostgreSQL 连接数飙升与锁等待诊断指南》
     4. 《Windows Server 与 AD 域账号频繁锁定排查手册》
     5. 《生产环境变更窗口门禁与灰度回滚合规制度》

---

## 2. 模块二：多场景专项智能体（Agent Studio，对标 WeOpsX OpsPilot）

### 2.1 数据与安全架构（`ai_agents`）
- 在 `/ai-copilot` 左侧增加 **「智能体切换器」**，并新增「智能体管理（Agent Studio）」配置抽屉（仅 `admin` 可新建/编辑/停用自定义 Agent）：
  - 字段：`id`, `slug` (UNIQUE), `name`, `description`, `role_badge`, `system_prompt` (TEXT), `bound_kb_ids` (JSONB，绑定可检索的知识库 ID 列表), `allowed_tool_categories` (JSONB，限定该 Agent 可用的只读工具分类子集，如 `["monitoring", "logging", "cicd", "cmdb"]`), `allow_readonly_script_exec` (Bool), `quick_prompts` (JSONB，3~4 条场景快捷提问), `is_builtin` (Bool), `enabled` (Bool)。
- **最高安全红线延续**：所有自定义 Agent 依然 100% 运行在 `ReadOnlyToolDispatcher` 物理隔离层之上，**绝不允许任何 Agent 突破只读边界执行 `WRITE` 工具或写变更脚本**！

### 2.2 预置 4 大商业级专项智能体
1. **`incident-rca-expert`（全局告警根因诊断专家，默认）**：绑定监控/日志/CI-CD/CMDB 全部只读工具 + 全部知识库，专注跨系统定位告警根因。
2. **`os-troubleshooter`（Linux / Windows 系统排障专家）**：绑定 CMDB + 主机指标 + 只读诊断脚本 + 系统 SOP 知识库。
3. **`db-middleware-expert`（数据库与中间件诊断专家）**：绑定日志 + BMC Discovery 软件依赖 + 中间件/DB 知识库。
4. **`compliance-auditor`（变更安全与合规审计顾问）**：绑定审计事件只读查询 + 变更合规知识库，不启用 SSH 诊断脚本。

### 2.3 RAG 引用溯源增强（防幻觉直观展示）
- 每次 Copilot 对话（Live LLM 与 Offline 双模）自动用用户提问检索该 Agent 绑定的已发布知识库 Top-3 切片，并注入上下文；
- 在 `ai_chat_messages` 中持久化 `kb_citations` (JSONB：`[{"doc_title", "kb_name", "score", "excerpt"}]`)；
- 前端对话气泡下方展示 **「📚 参考企业知识库（N 篇）」** 折叠卡片，点击可查看命中的内部 SOP 原文，让客户直观感知“AI 在按我们公司的规范排障”。

---

## 3. 模块三：ChatOps 群聊协同（飞书 / 企业微信 / 钉钉）

### 3.1 通道配置（`/integrations` 新增「通知与 ChatOps」Tab）
- 表 `notification_channels`：`id`, `name` (UNIQUE), `channel_type` (`feishu` / `wecom` / `dingtalk` / `generic_webhook`), `connection_mode` (`live` / `demo_mock`), `webhook_url` (AES-256-GCM 密文或校验后存储，建议 URL 含 token 参数直接 AES-256-GCM 加密落库，API 仅返回脱敏展示如 `https://open.feishu.cn/open-apis/bot/v2/hook/****`), `sign_secret_ciphertext` / `sign_secret_nonce` (可选飞书/钉钉加签密钥密文), `subscribed_events` (JSONB: `["ALERT_CRITICAL", "DAG_WAITING_APPROVAL", "COMMAND_BLOCKED", "INSPECTION_REPORT"]`), `enabled`, `created_by`, `created_at`。
- 表 `notification_logs`：记录每次推送事件类型、目标通道、卡片标题、发送状态（`SUCCESS` / `FAILED` / `DEMO_SIMULATED`）、耗时与脱敏错误摘要，支持在页面查看推送历史与一键「发送测试卡片」。

### 3.2 四大核心事件自动推送卡片（异步不阻塞主流程）
1. **`ALERT_CRITICAL`**：告警 Webhook 接入 `CRITICAL`/`HIGH` 告警时推送卡片（含告警标题、主机/环境、直达「AI 诊断」链接）；
2. **`DAG_WAITING_APPROVAL`**：DAG 编排遇到 `APPROVAL_NODE` 或灰度 `Canary Gate` 挂起时推送审批提醒卡片（含编排名、等待节点、直达审批执行页链接）；
3. **`COMMAND_BLOCKED`**：渲染后高危硬拦截或 WebSSH 命中 `BLOCK` 命令时推送红色安全警报卡片；
4. **`INSPECTION_REPORT`**：定时巡检报告生成后推送巡检健康评分卡片（总主机/健康数/异常数 + 直达报告链接）。
- 所有 Live HTTP 发送均经过 `url_guard.validate_connector_url` + `create_safe_async_client(follow_redirects=False)` 防 SSRF 与凭据泄露。

---

## 4. 模块四：BMC Helix / Ivanti 实战极简接入升级（核心实施破局点）

针对实际项目现场 **BMC Helix（AR System Filter REST Action）** 与 **Ivanti Neurons for ITSM（Quick Action Web Request）** 不擅长构造复杂嵌套 JSON、不方便写 HMAC 签名、且极难维护反向回调接收器的痛点，采用 **「外轻内重：外部极简 1 步触发，所有复杂反查、换票与回写全由本平台包办」** 的架构：

### 4.1 新增极简扁平触发接口（`POST /api/v1/integrations/itsm/{connector_id}/simple-trigger`）
- **鉴权极简**：同时兼容 `X-ITSM-Token: <secret>` 与 `Authorization: Bearer <secret>`（BMC Filter / Ivanti Web Request 均原生一行配置静态 Header，无需写脚本算签名）。
- **入参完全扁平（0 层嵌套，BMC/Ivanti 表单字段直接映射！）**：
  ```json
  {
    "ticket_no": "CHG000012345",
    "workflow": "m1-dag-live-2407",
    "hosts": "ci-prd-01,ci-prd-02",
    "requester": "zhangsan",
    "params": "NGINX_CONF=/etc/nginx/nginx.conf,DRY_RUN=false"
  }
  ```
  - `hosts`：支持逗号/分号分隔的 `ci_id` 或 `hostname` 字符串（也兼容数组）；
  - `params`：支持逗号分隔 `key=value` 字符串、JSON 字符串或字典，后端自动解析并脱敏入库；
  - **无需外部 ITSM 传入 `callback_url`、无需传入变更窗口时间** —— 后端复用全部既定安全红线（仅允许触发 `PUBLISHED` 编排 + 全部节点 `PUBLISHED` + 若涉及 `PRD` 写操作自动触发 `verify_change_gate` 反查校验）。

### 4.2 补齐 BMC Helix & Ivanti 真实协议鉴权与自动回写（`itsm_adapter.py`）
1. **BMC Helix ITSM 真实协议适配（`connector_type == 'bmc_helix'`）**：
   - 认证：支持静态 Token，或当 `auth_config` 配置 `username` + `password` 时，自动调用 `POST {base_url}/api/jwt/login`（`application/x-www-form-urlencoded`）换取 `AR-JWT` 令牌并在请求头附加 `Authorization: AR-JWT <token>`（同时支持 `follow_redirects=False` 与 `url_guard` 校验）；
   - 反查变更单：支持按 `field_mapping` 构造 `GET {base_url}/api/arsys/v1/entry/{change_form}?q='Infrastructure Change ID'="{ticket_no}"` 解析 `entries[0].values` 中的状态、计划窗口与关联 CI；
   - **自动回写 WorkLog（无需 BMC 配回调）**：执行完成后自动调用 `POST {base_url}/api/arsys/v1/entry/{worklog_form}` 写入执行状态、摘要与全量主机结果！
2. **Ivanti Neurons for ITSM 真实协议适配（`connector_type == 'ivanti'`）**：
   - 认证：支持 `Authorization: rest_api_key=<api_key>` 或 `Bearer <token>`；
   - 反查变更单：支持 OData 过滤 `GET {base_url}/api/odata/businessobject/changes?$filter=ChangeNumber eq '{ticket_no}'` 按 `field_mapping` 提取状态、计划开始/结束时间与关联 CI；
   - **自动回写 Journal Notes**：执行完成后自动调用 `POST {base_url}/api/odata/businessobject/journal__notess` 将执行摘要与审计 ID 写入对应变更单日志！
3. **前端「5 分钟现场接入向导」抽屉（`/integrations` → ITSM 适配器）**：
   - 每条 ITSM 适配器操作列新增 **「接入指引」** 按钮，打开抽屉按适配器类型（`自研 ITSM` / `BMC Helix` / `Ivanti`）一键展示：
     - 极简扁平触发 URL（一键复制）；
     - 静态 Header 配置模板；
     - 5 行扁平 JSON Body 示例（含 BMC Filter 字段变量 `${Infrastructure Change ID}$` 与 Ivanti `$(ChangeNumber)` 占位符对照！）；
     - 一键复制 `curl` 实测验证命令。

---

## 5. 数据库增量迁移设计（Alembic `0008_v2b_rag_agents_chatops`）

1. **`knowledge_bases`**：`id`, `name` (UNIQUE), `description`, `category`, `is_builtin`, `created_by`, `created_at`, `updated_at`
2. **`knowledge_documents`**：`id`, `kb_id` (FK CASCADE), `title`, `source_type` (`upload` / `manual` / `postmortem_feedback`), `source_ref_id` (Nullable，关联会话/执行 ID), `status` (`PENDING_REVIEW` / `PUBLISHED` / `ARCHIVED`), `content` (TEXT), `chunk_count` (Int), `created_by`, `reviewed_by`, `created_at`, `updated_at`
3. **`knowledge_chunks`**：`id`, `kb_id` (FK CASCADE, INDEX), `document_id` (FK CASCADE, INDEX), `chunk_index` (Int), `content` (TEXT), `keywords` (JSONB), `embedding_json` (JSONB, Nullable — 兼容 SQLite 单测与 PostgreSQL，PG 启用 `pgvector` 时同步维护向量检索), `created_at`
4. **`ai_agents`**：`id`, `slug` (UNIQUE), `name`, `description`, `role_badge`, `system_prompt` (TEXT), `bound_kb_ids` (JSONB), `allowed_tool_categories` (JSONB), `allow_readonly_script_exec` (Bool), `quick_prompts` (JSONB), `is_builtin` (Bool), `enabled` (Bool), `created_by`, `created_at`, `updated_at`
5. **`ai_chat_sessions` 增量列**：`agent_id` (UUID FK `ai_agents.id`, SET NULL, Nullable)
6. **`ai_chat_messages` 增量列**：`kb_citations` (JSONB, default `[]`)
7. **`notification_channels`**：`id`, `name` (UNIQUE), `channel_type`, `connection_mode`, `webhook_url_ciphertext` (TEXT), `webhook_url_nonce` (String 64), `webhook_url_masked` (String 256), `sign_secret_ciphertext` (TEXT, Nullable), `sign_secret_nonce` (String 64, Nullable), `subscribed_events` (JSONB), `enabled`, `created_by`, `created_at`, `updated_at`
8. **`notification_logs`**：`id`, `channel_id` (FK SET NULL), `channel_name`, `channel_type`, `event_type`, `title`, `status`, `duration_ms`, `error_message`, `payload_preview` (JSONB), `created_at`

---

## 6. V2.0-B 安全与体验验收红线（审核必查）

1. **SFTP 软链接防绕过**：`sftp_fetch_from_host` 对 `realpath` 二次敏感路径拦截生效（补单测）。
2. **自定义 Agent 物理只读铁律**：任何自定义/预置 `ai_agents` 均强制通过 `ReadOnlyToolDispatcher` 调度，严禁执行任何 `WRITE` 工具；`auditor` 即使切换至「系统排障专家」也绝无权触发 SSH 只读诊断脚本。
3. **知识库 RAG 审核边界**：通过故障复盘反哺生成的知识文档默认 `PENDING_REVIEW`，**未审核发布（`PUBLISHED`）的草稿绝不被 AI 检索召回**（防止未验证的错误经验污染 AI 排障）。
4. **ChatOps 凭据密文与 SSRF 红线**：群机器人 Webhook URL（内含敏感 Hook Token）与加签密钥全部 AES-256-GCM 密文存储，API 仅返回脱敏掩码 `****`；Live 推送严格过 `url_guard` + `follow_redirects=False`。
5. **BMC/Ivanti 极简触发安全不降级**：`simple-trigger` 虽然入参极简，但后端仍 100% 强制校验 `X-ITSM-Token` / `Bearer`、`PUBLISHED` 编排与脚本、`PRD` 变更窗口门禁、参数脱敏与全量审计；`auth_config` 凭据永不泄露至日志。

---

## 7. 给新开发窗口的 V2.0-B 启动指令（可直接复制）

> V2.0-A 验收通过，领导已正式认可我们的产品方向！现在启动 **V2.0-B 升级**，把 AI 能力正面拉齐并超越 WeOpsX OpsPilot，同时把 **BMC Helix / Ivanti 极简现场接入** 彻底打通。
>
> 请精读最新施工规范：
> - `docs/07-V2B知识库RAG与多智能体ChatOps升级规范.md`
>
> 请按规范完成 V2.0-B 全部交付（先顺手完成第 0 节的 4 项 V2.0-A 收口打磨）：
> 1. 先输出 V2.0-B 详细实施计划（含迁移 `0008_v2b_rag_agents_chatops`、RAG 混合检索与复盘反哺闭环、4 大预置专项 Agent 与 Agent Studio、飞书/企微/钉钉 ChatOps 卡片、以及 BMC Helix / Ivanti `simple-trigger` 极简扁平触发与 AR-JWT/OData 自动反查回写），确认后开始编码；
> 2. 务必守住第 6 节全部 **5 条安全与体验红线**（SFTP `realpath` 防软链接、Agent 物理只读隔离、知识库未审核不召回、ChatOps Webhook URL 加密脱敏与 SSRF 拦截、`simple-trigger` 安全门禁零降级、1440×900 零溢出零报错零外链）；
> 3. 补齐 V2.0-B `pytest` 自动化测试（保留并全量通过所有历史测试），通过前端 `tsc -b && vite build`，部署至 Linux 服务器 `http://103.229.213.140:8090` 实机验收后汇报！
