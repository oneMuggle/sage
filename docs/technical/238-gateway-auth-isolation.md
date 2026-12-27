# 238 · 认证网关与每用户实例隔离（M2）

> 2026-12-18 · 内网服务器化平台计划 M2（`docs/plans/2026-12-14_sage-intranet-platform.md` §5.2 / §6）
> 适用分支：main。`backend/auth_gateway/`：登录/会话、账号管理、每用户独立后端实例的
> 监管与反向代理；LDAP/OIDC 与独立管理页 UI 不在本期。

## 1. 形态

```
浏览器 ──HTTPS──▶ 反向代理（TLS 终止，可选）
                    │
               Sage 网关（python -m backend.auth_gateway serve :8443）
               ├─ /api/v1/auth/*    登录 / 注销 / me（网关本地）
               ├─ /api/v1/admin/*   账号管理（admin 会话）
               └─ 其余全部路径      → 验证会话 Cookie → 反代到用户实例
                    │ 注入 X-Sage-Local-Authorization: Bearer <实例令牌>
             每用户实例：python -m backend.main（独立端口/数据目录/DB/令牌）
```

- 包名：`backend/auth_gateway/`（既有 `backend/gateway/` 为消息平台网关包
  telegram/discord/slack 占用，本组件独立成包避免命名冲突）；
- 网关与每用户实例分进程：实例收到**最小环境白名单**（PATH/HOME/LANG 等基础
  变量 + 显式共享配置键 `SAGE_LOG_LEVEL`/`SAGE_LOG_TIMEZONE`/`SAGE_MINERU_BASE_URL`）
  `/TIER`/`TIMEOUT_SECONDS`、可用 `SAGE_GATEWAY_INSTANCE_ENV_PASSTHROUGH` 追加；
  宿主其它环境变量与凭据（含 `SAGE_MINERU_API_KEY` 等）不进实例），再显式注入 `SAGE_USER_DATA_DIR=<root>/users/<account_id>`、
  `SAGE_DB_PATH=<...>/sage.db`、`SAGE_LOCAL_AUTH_TOKEN=<minted>`、
  `SAGE_BACKEND_OWNERSHIP_TOKEN=<minted>`、`PYTHON_BACKEND_PORT`，并强制
  `SAGE_BACKEND_HOST=127.0.0.1`、`SAGE_WEB_MODE=1`（覆盖宿主环境，防串网）；
- 实例令牌只存网关内存句柄、不落盘（网关重启 → 实例重启获得新令牌；会话持久化在
  gateway.db，用户无需重新登录）。

## 2. 账号与会话

- 口令：stdlib `scrypt`（N=2^14 / r=8 / p=1，随机 16B 盐），格式 `scrypt$N$r$p$salt$dk`
  ——**对计划 §5.2「argon2id」的显式偏离**（内网零新增依赖；实测单次约
  50ms/16MiB；校验侧仅接受 N∈{2^14..2^17}、r=8、p∈{1,2,4} 的已知参数，参数内嵌
  可平滑升级）；口令至少 8 位（创建/重置校验）；登录体/口令字段上限 256 字符；
- 登录限速（进程内，双层）：同 (用户名, IP) 5 分钟内 5 次失败 → 锁 5 分钟；
  同 IP 5 分钟内 20 次失败（跨用户名轮换/喷洒）→ 锁 IP 5 分钟；同 IP 5 分钟内
  60 次尝试上限（限制 scrypt CPU 放大）；表容量上限 + 过期裁剪；审计节流 60s；
  成功登录只清用户级计数；
- 未知用户名 / 禁用账号也执行一次 scrypt 校验（等时化，降低用户名枚举信号）；
- 会话：cookie `sage_gateway_session` = 32B 随机令牌（`token_urlsafe`），**库内只存其
  SHA-256**（`auth_sessions.id`）；默认 TTL 7 天（`SAGE_GATEWAY_SESSION_TTL`），过期即删；
  `last_seen` 按 60s 节流更新；
- Cookie：`HttpOnly` + `SameSite=Lax` + `Secure`（`SAGE_GATEWAY_COOKIE_SECURE=0`
  仅限本地 http 调试）；
- 写操作（登录/注销/admin）带 Origin 守卫：存在 Origin 头且 netloc 与 Host 头不一致 → 403；
- 禁用账号 / 重置口令：删除该账号全部会话；禁用同时停止其实例。

## 3. 数据模型（`gateway.db`）

```sql
CREATE TABLE accounts (
  id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
  display_name TEXT, role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
  disabled INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL
);
CREATE TABLE auth_sessions (
  id TEXT PRIMARY KEY,  -- sha256(会话 cookie 令牌)
  account_id TEXT NOT NULL, created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL, last_seen INTEGER NOT NULL
);
CREATE TABLE user_instances (
  account_id TEXT PRIMARY KEY, port INTEGER NOT NULL, pid INTEGER,
  state TEXT NOT NULL DEFAULT 'stopped',  -- stopped|starting|running|failed
  data_dir TEXT NOT NULL, db_path TEXT NOT NULL,
  started_at INTEGER, last_health INTEGER
);
```

时间字段均为 Unix 秒整数。崩溃后实例保持 `running`（待巡检/下次请求按退避重拉），
连续 3 次失败 → `failed`（需 `restart_instance` 重置失败计数或管理员显式重启）。

## 4. 实例监管（`InstanceSupervisor`）

- 端口从 `SAGE_GATEWAY_PORT_START`（默认 8766）起扫描 50 个：避开已登记端口且本机空闲；
  启动时若端口被占用（残留进程）按一次失败计入退避；
- 启动：`subprocess_util.spawn_verified`（独立进程组）→ 轮询 `/health/proof`（带
  `X-Sage-Backend-Ownership` 并校验返回 `pid` 与本进程一致——防本机端口抢占
  TOCTOU；健康结果 5s 缓存、探活不走环境代理）；默认 30s 超时、0.25s 间隔；
- 崩溃：指数退避 1/2/5/15/60s，3 次失败标记 `failed`（记 warning）；`failed` 后由
  admin `POST /api/v1/admin/accounts/{id}/restart-instance` 或 CLI
  `restart-instance` 重置状态后重新拉起；
- 巡检（网关 lifespan 内 `SAGE_GATEWAY_MONITOR_INTERVAL` 默认 30s）：停用禁用账号实例；
  把 `state=running` 但无句柄的实例按退避重拉（覆盖网关重启场景）；
- 停止：POSIX 独立进程组先 `SIGTERM` → 5s 宽限 → 无条件对进程组补 `SIGKILL`
  （leader 先退出也会清孙进程）→ `kill_process_tree` 回收并记失败 warning；
  Windows 直接走 `kill_process_tree`（taskkill /T /F）；无独立进程组时
  terminate → 宽限 → kill；
- 停机：`shutdown()` 置停机标志（新启动被拒、巡检短路）并二次扫描兜底并发竞态；
- 并发：全局锁只保护字典，每账号独立锁串行化同账号生命周期操作（跨账号互不阻塞）；
  禁用账号（`start_instance` 入口校验）拒绝启动；
- 网关正常退出（lifespan shutdown）回收全部实例；**异常退出（如 kill -9）可能留下占用
  端口的残留进程**——再次启动因端口被占用报错并提示人工清理（不做 PID 复用误杀，保守
  fail-closed）。

## 5. 反向代理语义

- 认证：仅凭网关会话 Cookie；无会话 → 401 JSON；实例不可用 → 503；上游连接失败 → 502；
- 安全边界：上游地址只来自 supervisor 句柄（不接受客户端 Host/参数）；非安全方法
  （POST/PUT/PATCH/DELETE）补 Origin 同源校验（无 Origin 视为同源，`null` 拒绝）；
  路径用 `raw_path` 拼接（保真编码、拒绝 `..`/反斜杠/控制字符 → 400）；响应剥离
  `Set-Cookie` 与 hop-by-hop 头；`httpx.AsyncClient(trust_env=False)` 不受
  HTTP(S)_PROXY 影响（防实例令牌被环境代理截获）；
- **剥离**客户端自带的 `Cookie`、`Host`、hop-by-hop 头与 `X-Sage-Local-Authorization`
  （防伪造），统一注入网关持有的 `X-Sage-Local-Authorization: Bearer <实例令牌>`；
  其余 `Authorization` 照常透传（LLM 代理路径需携带上游 API key）；
- 请求体流式透传（chunked，兼容大附件）；响应流式直通（NDJSON/SSE 聊天不缓冲）；
  移除上游 `Content-Length`（由 Starlette 以 chunked 重新分帧）；
- 不支持 WebSocket（Sage 前端协议为 NDJSON/SSE over HTTP，无客户端 WS 依赖）。

## 6. CLI（`python -m backend.auth_gateway`）

| 命令 | 说明 |
|---|---|
| `serve [--host 127.0.0.1] [--port 8443]` | 启动网关 |
| `add-user <name> [--password P] [--display-name D] [--admin]` | 创建账号（口令缺省交互输入） |
| `reset-password <name>` | 重置口令并失效旧会话 |
| `disable <name>` / `enable <name>` | 禁用（清会话 + 停实例）/ 启用 |
| `restart-instance <name>` | 把实例状态标为待拉起（row→running）；由运行中网关巡检/请求拉起（优先用 admin `restart-instance` 端点以清内存退避） |
| `list-users` / `list-instances` | 列出账号 / 实例登记 |
| `migrate-data <name> --source-dir DIR [--source-db DB]` | P0 共享数据复制到该用户实例目录（目标必须为空；sqlite backup API 一致性复制，跳过 -wal/-shm） |

环境变量：`SAGE_GATEWAY_DATA_ROOT`（默认 `~/.sage/gateway`，gateway.db / audit.jsonl /
users/ 均在其中）、`SAGE_GATEWAY_DB`、`SAGE_GATEWAY_AUDIT`、`SAGE_GATEWAY_BACKEND_CWD`
（默认仓库根）、`SAGE_GATEWAY_PYTHON`（默认当前解释器）、`SAGE_GATEWAY_HOST/PORT`、
`SAGE_GATEWAY_COOKIE_SECURE`、`SAGE_GATEWAY_SESSION_TTL`、`SAGE_GATEWAY_HEALTH_TIMEOUT`、
`SAGE_GATEWAY_PORT_START`、`SAGE_GATEWAY_MONITOR_INTERVAL`。

审计：`<data_root>/audit.jsonl` 逐行 JSON——`login.succeeded` / `login.failed` /
`login.throttled` / `logout` / `account.created` / `account.updated` /
`account.password_reset` / `account.instance_restarted`（含 username/by/ip；不含口令
与会话令牌）。客户端 IP 取连接对端地址（不信任 X-Forwarded-For 最左值；反代场景由
uvicorn `--proxy-headers` + `forwarded_allow_ips` 改写）。

部署注意（反向代理）：反代需透传原始 Host（nginx `proxy_set_header Host $http_host;`），
否则带 Origin 的写请求会 403。

## 7. 安全注意

- 网关仍放在同机反向代理（HTTPS）之后；Cookie `Secure` 默认开启，http 调试才设 0；
- 文件权限：gateway.db（含 -wal/-shm）/audit.jsonl 默认 0600、数据目录 0700（CLI
  入口 umask 077 + 显式 chmod）；建议网关以专用系统用户运行；
- 多租户边界依赖实例 env 最小白名单：新增需全局共享的配置请显式加入
  `_ENV_PASSTHROUGH*`（勿透传宿主凭据类变量）；
- CLI `disable` 只改状态（独立进程无法杀子进程）：由运行中网关巡检回收（默认
  30s）；关闭巡检时需重启网关；`--password` 会进 shell 历史，生产请留空交互输入；
- `SAGE_GATEWAY_PYTHON` 建议指向服务器 venv 解释器绝对路径；
- 每用户实例以同一系统用户运行（M2 范围）；OS 级隔离（独立 uid/cgroup）后续评估；
- 异常退出残留实例不自动强杀（PID 复用误杀风险），按 §4 提示人工清理。

## 8. 测试

| 文件 | 覆盖 |
|---|---|
| `backend/tests/unit/gateway/test_gateway_store.py` | 账号 CRUD/重名/非法；会话增删改查/过期清理；实例 upsert/update/字段校验 |
| `backend/tests/unit/gateway/test_gateway_auth.py` | scrypt 往返/畸形拒绝/最短口令；Provider 认证（错密/未知/禁用）；会话签发/解析/过期删除/禁用拒绝；审计 JSONL |
| `backend/tests/unit/gateway/test_instance_supervisor.py` | 每用户 env 注入（独立目录/DB/端口/令牌，最小白名单不透传宿主凭据，强制回环 + Web 模式）；端口冲突规避/占用计失败退避；禁用账号拒绝启动；崩溃退避与重拉；3 次失败 failed + 手动 restart；巡检（重拉/停禁用）；`/health/proof` 身份校验（pid+ownership，绕开 HTTP_PROXY）；停机拒绝新启动；真实进程组终止清孙进程；P0 数据迁移（含目标嵌套/非法防护） |
| `backend/tests/api/test_gateway_app.py` | 登录/注销/me、Cookie 全属性（HttpOnly/SameSite/Path/Max-Age/Secure 开关）、错误口令与未知用户 401、Origin 守卫（含 `null`/代理非安全方法）、登录限流（5 次失败→429 + 轮换用户名按 IP 锁定）；反代注入实例令牌/剥离 cookie 与伪造 local-auth/Set-Cookie/方法体透传/NDJSON 流；503/502；过期与禁用会话（含禁用使活跃会话立即失效）；admin CRUD/权限/禁用停实例/restart-instance/审计事件；会话库内哈希存储 |

## 9. 边界与后续

- 仅 main（使用 py3.10+ 语法/asyncio.to_thread），不同步 release/win7；
- LDAP/OIDC Provider（`LocalAccountProvider` 同接口可插拔）、独立 Web 管理页 UI 不在本期；
- 按用户推送（M3，SSE 事件通道）与知识库服务（M4）另行交付。
