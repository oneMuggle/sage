# Sage 内网服务器化平台建设计划

> 计划状态：待评审
> 编写日期：2026-12-14
> 依据：2026-12-13 架构评估结论与汇报材料 `docs/reports/sage-intranet-platform-2026-12-13.pptx`
> 适用分支：`main`；`release/win7` 不参与服务器化改造（知识检索类客户端能力在 P1 完成后按需 cherry-pick，需 py3.8 适配）

---

## 1. 背景与目标

### 1.1 背景

Sage 当前是单机单用户桌面架构（Electron + 本机 FastAPI 后端）。内网服务器场景有四类需求：专业知识文档的知识管理、服务器应用（CFD / RAG / MinerU / 自编程序）统管、WebDAV 云盘智能接入、多用户多端协同。2026-12-13 评估结论：

| 需求 | 现状 | 关键缺口 |
|---|---|---|
| 知识管理 | 部分具备 | 缺统一知识库实体与全量文档持久索引 |
| 应用统管 | 部分具备 | 缺服务台账、常驻守护与通用 HTTP 调用 |
| 云盘接入（WebDAV） | 零基础 | 协议未实现；内网访问与索引积木可复用 |
| 多端协同（多用户） | 不满足 | 硬绑回环、单 token、单租户、无按用户推送 |

### 1.2 建设目标

- **G1 统一知识库**：专业资料统一入库，关键词 + 语义混合检索，答案可回溯到页码/图号。
- **G2 应用统管**：服务器应用集中登记、健康巡检、自动守护、统一调用。
- **G3 云盘智能接入**：WebDAV 云盘纳入知识体系，支持列举、读取、搜索、引用。
- **G4 多用户多端协同**：内网用户经认证从本地客户端安全接入，数据隔离，消息按用户定向推送；对外提供标准 MCP/REST 接口。

### 1.3 成功标准（验收口径）

- P0 结束时：3–5 名用户可从内网远程使用，完成「云盘/本地目录 → 入库 → 检索 → 带出处回答」端到端闭环。
- P1 结束时：多用户数据互不可见且有审计；主要资料类型（PDF/Office/扫描件）全量可检索；应用状态一屏可见、故障可自动发现。
- P2 结束时：WebDAV 原生连接器可用；外部 Agent 工具可通过 MCP 标准接入平台检索与服务能力。

---

## 2. 范围与非目标

### 2.1 范围内

- 服务器部署方案（headless 后端 + Web 前端 + 反向代理 + systemd）。
- 用户认证网关、每用户实例隔离、按用户消息推送。
- 统一知识库实体与索引管线（复用现有解析 / 检索 / 引用内核）。
- 应用服务台账、健康巡检与常驻守护。
- WebDAV 接入（P0 挂载验证 / MCP 原型 → P2 原生连接器）。
- 对外通用接口（REST + MCP）与内网出网治理统一。

### 2.2 非目标

- ❌ Electron 桌面端直连远程后端（P0/P1 用浏览器 Web 模式与 CLI，桌面端远程模式留待 P2 后评估）。
- ❌ 单进程多租户改造（采用每用户独立实例方案，见 D3；规模触达阈值后再评估）。
- ❌ 替换现有 LLM、科研流水线与研究功能。
- ❌ WebDAV 写入的产品化 UI（P2 仅提供 API 级写入能力）。
- ❌ 公网部署与互联网级安全加固（本计划仅面向内网/气隙环境）。

---

## 3. 总体架构与关键决策

### 3.1 目标架构（四层）

```
用户层    浏览器客户端 | 桌面客户端 | CLI 终端 | 其他 Agent 工具
             │ HTTPS（同源，经网关）
接入层    反向代理/网关：TLS · 用户认证 · 按用户事件通道
             │ 路由到用户实例 / 共享服务
平台层    Agent 内核（现有） | 知识库服务（新建） | 应用统管（扩展） | MCP 网关（扩展）
             │ 标准协议（HTTP / MCP）
内网服务  内网 LLM | Embedding 服务 | MinerU GPU | RAG 知识库 | CFD 应用 | WebDAV 云盘
```

### 3.2 关键决策（Decision Log）

| 编号 | 决策 | 理由 |
|---|---|---|
| D1 | 部署采用 headless 后端 + `dist-web` 静态托管 + 反向代理同源访问 | 现有 Web 模式已支持，同源部署天然规避 CORS；文档 152 已把该路线列为预留方向 |
| D2 | 后端保持绑定 `127.0.0.1`，由同机 nginx/caddy 反代对外 | 避免暴露内部 API；如必须直绑，新增 `SAGE_BACKEND_HOST` 环境变量（默认不改） |
| D3 | 多用户隔离采用「每用户独立后端实例 + 独立 `SAGE_USER_DATA_DIR` / `SAGE_DB_PATH`」 | 现有环境变量已支持数据目录与数据库分离；避免全表加 `user_id` 的结构性改造 |
| D4 | 统一认证放在网关：本地账号优先，LDAP/OIDC 作为可插拔 Provider | 内网常见账号体系；接口抽象后可后接 |
| D5 | 按用户推送使用 SSE 通道（网关持有连接，实例经内部接口投递） | EventSource 自动重连；认证走会话 cookie，不必在 URL 暴露 token |
| D6 | 知识库作为独立共享服务（`knowledge_service`），各用户实例通过 HTTP + 作用域 token 访问 | 索引/向量只建一份，避免每实例重复解析与嵌入；与 PPT 共享服务层一致 |
| D7 | 对外接口：Agent 工具用 MCP（`remote_mcp` 扩展），自研客户端用 REST + NDJSON/SSE | MCP 是 Agent 生态通用标准；流式协议已具备多订阅者 fan-out |
| D8 | 应用台账为平台级共享服务，按用户实例只读消费状态、按权限发起启停 | 服务器应用是全局资源，不应按用户重复定义 |

### 3.3 多用户拓扑

```
                    ┌─────────────────────────────┐
用户 A/B/C ──HTTPS──▶│ nginx / caddy（TLS 终止）    │
                    │  └ sage-gateway（认证+路由） │
                    │      ├─ 用户A实例 :876x      │
                    │      ├─ 用户B实例 :876x      │
                    │      └─ 用户C实例 :876x      │
                    │  └ knowledge_service :8770   │
                    │  └ managed_services 守护      │
                    └──────────────┬──────────────┘
                                   │ 内网 HTTP / MCP
                    LLM · Embedding · MinerU · RAG · CFD · WebDAV
```

每个用户实例使用独立端口、独立数据目录、独立数据库与独立 `SAGE_LOCAL_AUTH_TOKEN`（由网关生成并注入）；网关按登录会话把请求路由到对应实例。

---

## 4. 涉及文件与模块

| 改造域 | 现有可复用模块 | 新建 / 扩展 |
|---|---|---|
| 部署运维 | `backend/main.py`（启动入口）、`backend/cli/web.py`（Web 模式启动器）、`npm run build:web`、`docs/technical/152-web-fallback-mode.md` | `scripts/deploy/sage-backend.service`、`scripts/deploy/nginx.conf.example`、`scripts/deploy/backup.sh`、部署文档 |
| 认证与实例管理 | `SAGE_USER_DATA_DIR` / `SAGE_DB_PATH`（`backend/data/database.py:398`）、`LocalAuthMiddleware`（`backend/api/local_auth.py`）、`SecretBox`（`backend/services/secret_box.py`） | `backend/auth_gateway/`（`app.py`、`auth/`、`router.py`、`instances.py`）、`backend/services/instance_supervisor.py`、`backend/api/auth_routes.py`、前端登录页 |
| 按用户推送 | `backend/api/chat_stream_registry.py`（多订阅者队列 fan-out）、`backend/orchestration/event_hub.py`、`notification_outbox` | `backend/services/user_channel_registry.py`、`backend/api/user_events_routes.py`、`src/shared/api/userEvents.ts` |
| 知识库 | `backend/literature/fulltext_index.py`（FTS5 CJK bigram + 向量 + RRF）、`backend/tools/workspace_index.py`（增量索引）、`backend/memory/embedder.py`（OnnxEmbedder 离线向量）、`backend/services/document_parse/`、`backend/tools/parse_document_tool.py`、`backend/services/ocr/` | `backend/knowledge_service/`（`app.py`、`store.py`、`indexer.py`、`search.py`）、`backend/tools/kb_tools.py`、`src/pages/knowledge/` |
| 应用台账 | `backend/services/external_services/{spec,builtin,registry,settings}.py`、`backend/services/job_registry.py`、`backend/services/scheduler.py`、`backend/tools/subprocess_util.py`、`backend/tools/permissions.py` | `backend/services/managed_services/`（`supervisor.py`、`probes.py`、`store.py`）、`backend/tools/http_request_tool.py`、前端应用台账看板 |
| WebDAV | `backend/domain/network_policy.py`、`backend/tools/http_site_gate.py`、`SecretBox`、`backend/mcp/`（MCP 客户端） | P0：`scripts/webdav-mcp-server/`（原型）；P2：`backend/connectors/webdav.py` + `webdav_*` 工具 |
| 网络治理 | `backend/domain/network_policy.py`、`backend/tools/bash_tool.py`、`backend/tools/execute_code_tool.py`、`backend/mcp/` | `backend/services/egress_guard.py`（统一出网守卫，覆盖 bash/execute_code/MCP） |
| 前端接入 | `src/shared/api/webTransport.ts`、`src/shared/api/backendRequest.ts`、`src/platform.ts` | 登录/用户管理页、知识库页、应用台账页、SSE 推送订阅 |

约束：新模块遵守六边形分层与 import-linter 契约（`backend/pyproject.toml`）；共享模块若需 win7 同步必须兼容 py3.8；测试遵循 `backend/tests/unit|api|integration` 目录约定。

---

## 5. 技术方案

### 5.1 部署（P0）

- 构建：`npm run build:web` 产出 `dist-web/`；后端以 `SAGE_WEB_MODE=1` 托管静态资源并挂载 `/api/v1/*`。
- 进程：systemd 管理 `python -m backend.main`（`EnvironmentFile` 注入 `SAGE_LOCAL_AUTH_TOKEN`、`SAGE_USER_DATA_DIR`、`PYTHON_BACKEND_PORT`），`Restart=always`。
- 反向代理：nginx/caddy 监听 443，反代 `127.0.0.1:8765`；必须配置：
  - `proxy_buffering off;`（NDJSON/SSE 流式不缓冲）
  - `proxy_read_timeout` 加大（长连接）
  - HTTPS（内网 CA 签发证书）
- P0 认证口径：单一共享 token（URL `?token=` 或登录页粘贴），仅限 3–5 名可信用户试点；P1 由网关认证替代。
- 新增可选环境变量：`SAGE_BACKEND_HOST`（默认 `127.0.0.1`，修改 `backend/main.py` 与 `backend/cli/web.py` 的 `uvicorn.run(host=...)`）。
- 备份：`scripts/deploy/backup.sh` 每日备份 `sage.db`、`SAGE_USER_DATA_DIR`、知识库索引目录；保留 14 天。

### 5.2 认证网关与每用户实例（P1）

#### 数据模型（网关库 `gateway.db`）

```sql
CREATE TABLE accounts (
  id TEXT PRIMARY KEY,            -- uuid
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,    -- stdlib scrypt（对 argon2id 的显式偏离，见 docs/technical/238 §2）
  display_name TEXT,
  role TEXT NOT NULL DEFAULT 'user',  -- user | admin
  disabled INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE TABLE auth_sessions (
  id TEXT PRIMARY KEY,            -- sha256(会话 cookie 令牌)；库内不存明文
  account_id TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  last_seen INTEGER NOT NULL
);
CREATE TABLE user_instances (
  account_id TEXT PRIMARY KEY,
  port INTEGER NOT NULL,
  pid INTEGER,
  state TEXT NOT NULL,            -- stopped | starting | running | failed
  data_dir TEXT NOT NULL,
  db_path TEXT NOT NULL,
  started_at INTEGER,
  last_health INTEGER
);
```

#### 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/auth/login` | 用户名密码 → 会话 cookie（HttpOnly/Secure/SameSite=Lax） |
| POST | `/api/v1/auth/logout` | 注销会话，联动停止用户实例（可选） |
| GET | `/api/v1/auth/me` | 当前用户信息 |
| GET/POST/PATCH/DELETE | `/api/v1/admin/accounts` | 管理员账号管理（创建/重置/禁用） |

#### 实例监管（`instance_supervisor.py`）

- 启动：为账号分配端口（8766 起），生成实例 token，`spawn [python, -m, backend.main]`，注入 `SAGE_USER_DATA_DIR=<root>/users/<id>`、`SAGE_DB_PATH=<dir>/sage.db`、`SAGE_LOCAL_AUTH_TOKEN=<minted>`、`PYTHON_BACKEND_PORT=<port>`；轮询 `/health` 就绪（沿用 Electron `spawnBackend` 的探活范式）。
- 停止：SIGTERM → 宽限 → SIGKILL（复用 `subprocess_util.kill_process_tree`）。
- 崩溃重启：指数退避（1/2/5/15/60s，上限 3 次后标记 failed 并告警）。
- 端口冲突：启动前预检，冲突则顺延。
- 认证 Provider 抽象：`AccountProvider`（local / LDAP / OIDC），本地实现优先。

#### 路由

网关按会话 cookie 解析 `account_id` → 查 `user_instances.port` → 反向代理到实例；静态资源（`dist-web`）由网关或后端实例统一提供。CLI 以 `--attach-url` 加 per-user token 接入（token 由网关 `/auth/cli-token` 签发）。

### 5.3 按用户消息推送（P1）

- 连接注册表（网关进程内 + 可选持久化）：`user_id → {device_id → queue}`。
- 端点：`GET /api/v1/user/events`（`text/event-stream`），认证走会话 cookie；支持 `Last-Event-ID` 断点续传（复用 `EventHub` 的 replay 思路）。
- 服务端 API：`push_to_user(user_id, event, device_id=None)`；实例经内部接口 `POST http://127.0.0.1:<gateway>/internal/push`（内部 token + 仅回环）投递。
- 接入现有事件源：通知 outbox、定时任务完成、审批/提问事件（带目标用户）、后台作业完成；旧版全局广播保留为同用户内多设备 fan-out。
- 前端：登录后建立 EventSource 订阅；断线自动重连；事件去重（`event_id`）。

### 5.4 统一知识库（P1）

#### 实体与权限

```sql
CREATE TABLE knowledge_bases (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  roots TEXT NOT NULL,          -- JSON: 本地目录 / webdav:// 挂载路径
  owner_id TEXT, visibility TEXT NOT NULL DEFAULT 'team',  -- private | team
  embed_model TEXT, created_at INTEGER NOT NULL, status TEXT NOT NULL
);
CREATE TABLE kb_permissions (
  kb_id TEXT NOT NULL, account_id TEXT NOT NULL, role TEXT NOT NULL,  -- reader | writer | admin
  PRIMARY KEY (kb_id, account_id)
);
CREATE TABLE kb_documents (
  id TEXT PRIMARY KEY, kb_id TEXT NOT NULL, path TEXT NOT NULL,
  size INTEGER, mtime INTEGER, content_hash TEXT, etag TEXT,
  status TEXT NOT NULL,        -- pending | indexing | ready | failed
  error TEXT, updated_at INTEGER
);
```

#### 索引管线

`发现（目录扫描 / WebDAV 清单）→ 解析（本地引擎 / OCR / MinerU）→ 分块（沿用 fulltext_index.chunk_text）→ 嵌入（默认 OnnxEmbedder 离线 bge-small-zh；可选内网 Embedding 端点）→ 索引（FTS5 CJK bigram + vectors + RRF）→ manifest 增量（path+mtime+size+hash，变化才重建）`

- 索引存储：`<knowledge-root>/index/<kb_id>/index.sqlite3`（表结构复用 `literature/fulltext_index.py`：`chunks / chunks_fts / vectors / meta`）。
- 失败语义 fail-open：单文档解析失败标记 `failed` 并继续；检索异常返回空命中，不阻塞问答。
- 后台任务：每文档一个 JobRegistry 作业（并发上限可配），状态 API + 前端可视化；服务重启后未完成作业按 `adopt_or_fail` 策略结算。
- 检索工具（READ 风险）：`kb_search(query, kb_ids?, top_k)`、`kb_read(doc_id, section?)`、`kb_cite(result_id)`；输出带 `doc_id/page/图号` 引用元数据；聊天链路仿 `chat/specialist_knowledge.py` 注入 `<knowledge_context>`。
- 格式阶梯：首期 PDF/DOCX/XLSX/PPTX + 扫描件 OCR + MinerU 升级；P1.5 补旧版 Office（服务器 LibreOffice 无头转换）与 EPUB；CSV/Parquet 增加表格索引（列名 + 统计摘要 + 采样行）。

#### 离线语义

- 默认使用本地 ONNX 向量（完全离线）；内网配置了 OpenAI 兼容 `/embeddings` 端点时按 KB 切换；`meta.embed_model` 记录模型，变更触发全量重建。

### 5.5 应用服务台账（P1）

- `ExternalServiceSpec` 扩展字段（保持向后兼容）：

```python
ExternalServiceSpec(
    # 现有：name/preference_key/title/api_prefix/defaults/aliases/env_bindings/secret_fields
    kind="http",                       # http | mcp | process
    command=None, cwd=None, env_refs=(),   # process 型应用
    port=None,
    health_check=None,                 # {"type": "http|tcp|cmd", "target": "...", "interval_s": 30}
    restart_policy="on-failure",       # never | on-failure | always
    restart_backoff=(1, 2, 5, 15, 60),
    exposes_tools=(),                  # 关联 MCP server 名 / 内置工具名
)
```

- 存储：`managed_services.json`（原子写，凭据走 SecretBox）+ `service_health_events` 表（状态迁移与探活结果）。
- `ManagedServiceSupervisor`：状态机 `STOPPED → STARTING → RUNNING → FAILED → BACKOFF`；端口预检；PID+启动时间双因子身份；崩溃按策略重启；手动 stop/start/restart。
- 健康巡检：注册一个平台级调度任务（每 30–60s 扫描全部服务执行探针），异常写 health_events 并走 `push_to_user` 通知管理员；用现有 `SchedulerService.register_system_task` 落地。
- 通用 HTTP 工具 `http_request`：GET/POST/PUT/DELETE/PATCH；headers/JSON body；超时、响应体上限（1 MiB）、请求体上限（1 MiB）；风险 `EXTERNAL`；执行前过 `NetworkPolicy.check_host` 与 `http_site_gate`；禁止回显凭据。
- 无 MCP 的应用：用 `SKILL.md` 封装操作 SOP（allowed-tools 限权），示例：启动 CFD 算例、查询 RAG 服务状态。

### 5.6 WebDAV 接入（P0 原型 → P2 连接器）

#### P0：两条快速验证路径

1. **OS 挂载**：服务器/客户端 `davfs2` 挂载为本地目录 → 登记为 Sage 项目/工作区 → `read_file`/`list_dir` 立即可用；文本类文件可被工作区索引增量索引。
   - 注意：网络文件系统 mtime/size 不可靠，知识库索引必须以内容 hash 复核。
2. **WebDAV MCP 原型**：`scripts/webdav-mcp-server/`（Python + httpx）暴露 `webdav_list / webdav_stat / webdav_read`；PROPFIND（Depth 1）解析 XML `multistatus`；Basic/Bearer 认证；在 Settings → MCP 中配置 URL + headers。
   - 前置修复：MCP 配置 headers 目前明文落盘 → 迁移至 SecretBox 加密（或强制走环境变量文件）；`McpTool` 声明 `EXTERNAL` 风险并接入审计。

#### P2：原生连接器

- `backend/connectors/webdav.py`：`PROPFIND / GET / PUT / MOVE / DELETE`；配置存 preferences（新 key 入 `settings_repo.KEYS` 白名单），用户名/密码走 SecretBox。
- 工具：`webdav_list / stat / read / download`（READ/EXTERNAL）；写入（PUT/MOVE）默认关闭，需显式开启并走审批。
- 增量同步：`(path, etag, mtime, size, content_hash)` manifest；etag 优先、hash 兜底；与知识库管线共用分块/索引内核。
- 测试：本地起 fake WebDAV server（`tests/fixtures/webdav_server.py`）覆盖列举、下载、鉴权失败、etag 变更、断线重试。

### 5.7 对外通用接口（P1 → P2）

- REST：`/api/v1/*` 保持版本化契约；per-user token；OpenAPI 文档受认证保护。
- MCP：扩展 `backend/remote_mcp/` 为平台网关形态——保留工作区工具，同时把知识库检索、应用状态查询暴露为 MCP 工具；每用户实例的 MCP 端点经网关按用户路由。
- CLI：`sage --attach-url https://sage.internal --token <per-user>` 直接可用。
- 为外部 Agent 提供接入样例（Claude Code / 自定义脚本）与最小权限 token 管理页。

---

## 6. 实施步骤（里程碑）

> 工期按 1 名后端 + 1 名前端 + 兼职测试估算，可根据实际资源伸缩；每个里程碑独立可验收。

### M0 · 部署准备（3–5 天）

- [ ] 确认内网 LLM / Embedding / MinerU / WebDAV / 内网 CA 就绪情况，形成环境清单（需现场确认）
- [x] 新增 `SAGE_BACKEND_HOST` 可选环境变量（默认行为不变）
- [x] 编写 systemd unit、nginx/caddy 示例配置（流式不缓冲）与备份脚本
- [x] 部署文档初稿（安装、升级、备份恢复、排障）→ `docs/technical/231-server-deployment.md`

验收：服务器一台机器可按文档从零部署并跑通 `/health` 与 Web 页面登录。

### M1 · P0 试点验证（2 周）

- [ ] `npm run build:web` + `SAGE_WEB_MODE=1` 服务器部署
- [ ] 3–5 名用户通过浏览器与 CLI 远程使用（共享 token）
- [ ] WebDAV 挂载（或 MCP 原型）接入试点目录并登记为项目/工作区
- [ ] 选定一个专业知识库目录，走通「入库 → FTS/语义检索 → 带出处回答」
- [ ] 记录性能基线（检索延迟、检索命中率、用户反馈）

验收：端到端闭环演示；形成 P1 需求校准清单（知识库规模、资料类型、账号范围）。

### M2 · 认证网关与实例隔离（4–6 周）

- [x] `backend/auth_gateway/`：登录/注销/会话、静态资源路由、实例反代
- [x] `accounts` / `auth_sessions` / `user_instances` 数据模型与迁移
- [x] `instance_supervisor`：端口分配、token 注入、探活、崩溃重启、停止回收
- [x] 每用户独立 `SAGE_USER_DATA_DIR` / `SAGE_DB_PATH`；P0 试点数据迁移脚本（`migrate-data` 子命令）
- [x] 管理员账号管理（CLI 优先，Web 管理页次之）与认证审计 —— CLI + admin REST API + `audit.jsonl`；独立管理页 UI 不在本期
- [ ] （可选）LDAP/OIDC Provider 适配

验收：两个用户并发登录，会话、记忆、设置互不可见；杀掉用户实例进程后自动恢复；网关重启后用户重新认证可继续使用；安全评审（认证/用户数据）通过。
（注：本地单测/集成已覆盖门禁与隔离注入；真机双用户并发验收待内网部署。）

### M3 · 按用户推送（2–3 周）

- [ ] `user_channel_registry` + `GET /api/v1/user/events`（SSE，cookie 认证）
- [ ] 实例 → 网关内部投递接口（回环 + 内部 token）
- [ ] 通知 outbox、审批/提问、定时任务完成事件接入定向推送
- [ ] 前端 EventSource 订阅、重连与去重
- [ ] 多设备同用户 fan-out 语义

验收：用户 A 的审批请求只出现在 A 的客户端；A 在两台设备登录均收到通知；断网 30s 后自动重连补发（按 Last-Event-ID）。

### M4 · 统一知识库（4–6 周）

- [ ] `knowledge_service`：KB CRUD、权限、文档清单、状态 API
- [ ] 索引管线：发现/解析/分块/嵌入/FTS+向量/增量 manifest
- [ ] 后台索引作业与状态可视化；失败重试与 fail-open
- [ ] `kb_search / kb_read / kb_cite` 工具与聊天注入（带页码/图号引用）
- [ ] 默认离线 ONNX 向量；可选内网 Embedding 端点
- [ ] （P1.5）旧版 Office / EPUB 解析；CSV/Parquet 表格索引

验收：试点知识库全量文档可检索；检索结果带可点击引用并可在聊天中溯源；新增/修改文档在下一轮索引后自动生效；服务重启不丢索引。

### M5 · 应用台账与巡检（3–4 周）

- [ ] `ExternalServiceSpec` 生命周期字段扩展（向后兼容旧配置）
- [ ] `ManagedServiceSupervisor`：启动/停止/重启、退避、端口预检、状态机
- [ ] 健康探针（http/tcp/cmd）与 `service_health_events` 台账
- [ ] 平台级巡检调度任务 + 管理员定向告警（依赖 M3）
- [ ] `http_request` 工具（网络策略 + 站点闸门 + 体积上限）
- [ ] 应用台账前端看板（状态、端口、最近异常、手动操作）

验收：登记 MinerU/RAG/示例 CFD 服务；手工 kill 进程后按策略自动拉起；看板状态与真实状态一致；`http_request` 调用内网白名单外地址被拒绝。

### M6 · WebDAV 原生连接器（4–6 周，P2）

- [ ] `backend/connectors/webdav.py`：PROPFIND/GET/PUT/MOVE，XML 解析与错误映射
- [ ] 配置与凭据：preferences + SecretBox；网络策略与站点闸门
- [ ] `webdav_*` 工具注册与权限矩阵（写操作默认关闭）
- [ ] etag + hash 增量同步接入知识库管线
- [ ] fake WebDAV server 测试（列举/下载/鉴权失败/etag 变化/重试）

验收：云盘目录可列举、按需读取、全量/增量入库检索；凭据不出现在日志与 API 响应；故障时返回可读错误。

### M7 · 治理统一与接口标准化（2–4 周，P2）

- [ ] `egress_guard`：bash / execute_code / MCP / http_request 统一过网络策略
- [ ] MCP 网关：知识库工具、应用状态工具对外暴露；per-user token 管理
- [ ] API 文档、部署运维手册、用户手册（登录、知识库、云盘、应用看板）
- [ ] 外部 Agent 接入样例与最小权限说明
- [ ] 全链路安全评审与压测（网关并发、SSE 长连接）

验收：外部 Agent 通过 MCP 完成一次「检索知识库 → 读取应用状态」；白名单外访问在全部通道被拒绝；运维文档可从零复现部署。

---

## 7. 测试、质量与安全

- 每个里程碑按 TDD 推进；新代码单元测试覆盖率 ≥ 80%；CI（`backend/tests` + `vitest`）全绿方可合并。
- 安全评审触发点（提交前必做）：M2 认证与用户数据、M3 推送鉴权、M4 文件路径与检索注入、M5 进程控制与 `http_request`、M6 凭据与外网访问。
- 关键回归：多用户隔离（A 不能列出 B 的会话/记忆/知识库）、越权工具调用、SSE 断线重连、索引损坏 fail-open、实例崩溃恢复。
- 性能基线：网关 50 并发登录 + 20 条 SSE 长连接；知识库 1 万文档级索引构建时长与检索 P95（P0 结束时采集真实数据后校准目标值）。

---

## 8. 风险评估与依赖

| 风险 | 等级 | 应对 |
|---|---|---|
| 内网缺少 LLM / Embedding 端点 | 高（前提） | 优先部署 OpenAI 兼容模型服务；知识库默认本地 ONNX 向量，不强依赖 |
| 网关成为单点故障 | 中 | 网关无状态会话（DB 存储）+ systemd 自动重启；实例故障不影响其他用户 |
| 每用户实例资源占用随人数线性增长 | 中 | 实例空闲休眠策略（可选）；设定人数阈值（如 30–50 人）触发多租户重评估 |
| Linux 服务器 keyring 不可用导致 SecretBox 降级 | 中 | 规划文件级加密密钥托管（0600 密钥文件），doctor 检查项告警 |
| Web 模式桌面功能降级影响使用习惯 | 中 | P0 明确降级清单；大文件上传走附件 API；桌面端远程模式列入 P2 后评估 |
| 网络文件系统 mtime/size 不可靠 | 中 | 索引以内容 hash 复核；etag 优先 |
| 认证体系变更影响既有本地用法 | 中 | P0 保持共享 token 模式；认证为增量路径，本地桌面模式不受影响 |
| SQLite 并发上限 | 低–中 | 每用户独立库；备份与 WAL 校验；规模增长后评估 PostgreSQL |
| 外部服务依赖（MinerU GPU、WebDAV 账号、内网 CA）延期 | 中 | M0 环境清单前置确认；对应里程碑可降级验证（本地 OCR / OS 挂载） |

---

## 9. 运维与文档交付

- 部署：systemd unit、反代示例、备份脚本进入 `scripts/deploy/`；`docs/technical/` 新增章节（部署与运维、认证与多租户、知识库、应用台账、WebDAV 连接器、对外接口）。
- 用户：`docs/user-manual/` 新增「登录与接入」「知识库使用」「云盘资料检索」「应用状态看板」。
- 监控：复用 doctor 与任务健康聚合；新增网关健康、实例状态、索引作业积压、服务探活失败告警指标。
- 本计划完成后按文档规范合并进技术手册并删除本计划文件。

---

## 10. 待确认事项（Open Questions）

| # | 问题 | 建议默认 | 需何时确认 |
|---|---|---|---|
| Q1 | 认证源：本地账号 / LDAP / OIDC | 本地账号先行，Provider 可插拔 | M2 开始前 |
| Q2 | 知识库所有权模型：个人 / 项目 / 团队 | 团队共享 + 按 KB 授权 | M4 开始前 |
| Q3 | WebDAV 是否需要写入 | P2 仅只读 + 受控写入 | M6 开始前 |
| Q4 | 内网 LLM / Embedding 端点选型与配额 | OpenAI 兼容端点 | M0 期间 |
| Q5 | P0 试点用户与知识库范围 | 3–5 人 + 1 个专业文档库 | M1 开始前 |
| Q6 | 桌面客户端是否需要远程直连模式 | P0/P1 不做（浏览器 + CLI） | P2 复盘时 |

---

## 附：参考

- 评估与汇报材料：`docs/reports/sage-intranet-platform-2026-12-13.pptx`
- 关键现存能力文档：`docs/technical/152-web-fallback-mode.md`（Web 模式）、`docs/technical/211-sage-console.md`（CLI 瘦客户端）、`docs/technical/46-intranet-web-access.md`（内网网络模式）、`docs/technical/154-mineru-deployment.md`（MinerU 内网部署）、`docs/technical/34-mcp-multi-server.md`（MCP 多服务器）、`docs/technical/207-literature-fulltext-grounding.md`（FTS5 + 向量混合检索）、`docs/technical/174-selfhosted-service-framework.md`（自部署服务注册）
