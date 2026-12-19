# 233 · WebDAV MCP 原型 + MCP 配置敏感值加密 + MCP 工具按执行面门禁

> 2026-12-18 · 内网服务器化平台计划 M1 代码侧前置（`docs/plans/2026-12-14_sage-intranet-platform.md` §5.6）
> 适用分支：main。三件事：WebDAV MCP 原型服务器（P0 验证路径）、MCP 配置
> env/headers 敏感值 SecretBox 落盘加密、MCP 工具按外部执行面门禁（EXECUTE）。

## 1. WebDAV MCP 原型服务器

`scripts/webdav-mcp-server/server.py`：零第三方依赖（stdlib only）的 stdio MCP 服务器
（每行一条 JSON-RPC 2.0，与 `backend/mcp/client.py` 一致）。把内网 WebDAV 云盘暴露为
三个只读工具：

| 工具 | 行为 |
|---|---|
| `webdav_list` | PROPFIND Depth 1 列目录；排除自身条目；目录在前按名排序；上限 500 条 |
| `webdav_stat` | PROPFIND Depth 0 单条目元数据（size / etag / modified / is_dir） |
| `webdav_read` | GET 读取文本文件；上限 `WEBDAV_MAX_READ_BYTES`（默认 256 KiB），超限截断并标注 `truncated` |

配置全走环境变量：`WEBDAV_BASE_URL`（必填）、Basic（`WEBDAV_USERNAME`/`WEBDAV_PASSWORD`）
或 Bearer（`WEBDAV_BEARER_TOKEN`，优先）、`WEBDAV_VERIFY_TLS`（内网自签设 0）、
`WEBDAV_TIMEOUT`、`WEBDAV_MAX_READ_BYTES`、`WEBDAV_ALLOWED_HOSTS`（缺省仅 BASE_URL 的 host）。
配置错误以退出码 1 结束并在 stderr 给出原因（MCP 池标记 FAILED）。

安全自查（服务器内）：
- 路径仅接受云盘内相对路径：拒绝 `..` 段、NUL、反斜杠；逐段百分号编码后拼到 base URL；
- 3xx 重定向由 `http_request` 显式循环处理（`_NoRedirectHandler` + `_resolve_redirect`）：保留 PROPFIND 方法与请求体，逐跳校验协议（禁 https→http 降级）与 host 白名单，跨 origin 丢弃 Authorization；
- 读取字节上限 + PROPFIND 响应上限（8 MiB）。

接入方式（Settings → MCP / `POST /api/v1/mcp/servers`）与完整配置示例见
`scripts/webdav-mcp-server/README.md`。工具在 LLM 侧名为 `mcp__webdav__webdav_*`。

## 2. MCP 配置敏感值落盘加密（SecretBox）

此前 `$SAGE_USER_DATA_DIR/mcp_servers.json` 中 `env` / `headers` 全部明文落盘
（`mcp_routes` 只在 GET 响应里脱敏）。现改为：

- `backend/mcp/config.py` 新增 `SENSITIVE_KEY_MARKERS`（与 REST 脱敏共用同一组标记，
  `mcp_routes.REDACT_KEY_MARKERS` 改为引用该常量）与 `is_sensitive_field()`；
- **写盘**（`save_user_server_configs`）：键名命中敏感标记的非空字符串值经
  `SecretBox.encrypt_secret` 加密为 `enc:<scheme>:v1:<payload>`（已 `enc:` 包裹跳过，
  幂等）；account 命名 `mcp:{server}:{env|headers}:{key}`；
- **读盘**（`_config_from_dict`）：敏感键的 `enc:` 密文透明解密（与写侧
  `is_sensitive_field` 口径对称，非敏感键即使以 `enc:` 开头也原样保留）；旧明文
  条目原样兼容并在下次保存时自动迁移；解密失败（换机器/后端不可用）**保留原密文**
  并 `logger.error`（不覆盖磁盘密文；运行时认证失败提示重新录入凭据）；
- 加密失败 / `scheme=none` 平台：fail-open 保留明文（与 `secret_box` 既有诚实
  降级语义一致）。

## 3. MCP 工具按外部执行面门禁（EXECUTE）

此前 `mcp__*` 不在 `TOOL_CAPABILITIES` 表里，`classify_tool` 回退 `WRITE`（默认
WORKSPACE_WRITE 模式免审批放行）；`McpTool` 等也未覆写 `BaseTool.risk`（默认 READ，
并发池将其视为并发安全）。现对齐如下：

- `backend/tools/permissions.py`：`classify_tool` 对 `mcp__` 前缀（单一来源
  `backend.domain.tool_names.MCP_TOOL_PREFIX`）归 `ToolCapability.EXECUTE`（与
  `plugin__` 同策略）——read_only 拒绝；workspace_write / prompt 逐次审批；
  full_access 放行；
- `backend/api/permission_routes.py`：`_derive_remembered_pattern` 对 `mcp__` 工具
  返回 None——审批弹窗的 remember（持久化/会话级 allow 规则）一律降级为不记住，
  保持逐次确认；
- 渐进式授权（`TrustEscalationEnforcer`）与编排自动批准（`AutoApproveEnforcer`）：
  对 `mcp__` 工具显式保留人工审批（不自动放行，即使入参含 `command` 字段）；
- `McpTool` / `McpResourceTool` / `McpPromptTool` 声明 `risk = RiskClass.EXTERNAL`
  （与权限引擎 RiskClass 语义一致；`agent.py` 的并发安全判定不再将其视为 READ
  并发工具）；
- 审计：`post_tool_use` 观察钩子（`backend/hooks/builtin_audit.py`）在 agent 循环中
  对所有工具统一触发，MCP 工具调用天然写入 `~/.sage/audit.jsonl`。

注意：内置 `drawio` / `zotero` 等 MCP 工具同样进入该口径——默认 `workspace_write`
模式下每次调用需要用户审批（计划 §5.6 的预期收紧）。

## 4. 测试

| 文件 | 覆盖 |
|---|---|
| `backend/tests/unit/test_webdav_mcp_server.py` | 路径校验/`..` 拒绝/XML 解析/DOCTYPE 拒绝（含 UTF-16）/编码 base path 单测；本地假 WebDAV 服务 + 真实 `McpClient` 端到端（list/stat/read、isError、读上限截断、缺 BASE_URL 退出码 1）；301 目录重定向跟随、重定向越白名单/降级/协议拒绝/跳数上限、跨 origin 丢弃 Authorization、Bearer 认证、VERIFY_TLS 空白值、ALLOWED_HOSTS 端口归一与 base host 校验、超大 PROPFIND |
| `backend/tests/unit/mcp/test_mcp_config_secrets.py` | 敏感值加密落盘、roundtrip 解密、旧明文迁移、解密失败保留密文且保存不覆盖、非敏感 `enc:` 值不误解密、scheme=none 明文、敏感键判定 |
| `backend/tests/unit/mcp/test_mcp_tool_risk.py` | 三个 MCP 工具类 `risk is RiskClass.EXTERNAL` |
| `backend/tests/unit/test_mcp_permission_gating.py` | `classify_tool` 对 `mcp__` → EXECUTE；模式矩阵（read_only 拒/默认审批/full 放行）；TrustEscalation 与 AutoApprove 两个包装器均不自动放行（含 `command` 入参）；remember 派生返回 None |

## 5. 边界与后续

- 原型只读（无 PUT/MOVE/DELETE/搜索）；与知识库索引管线整合、原生 WebDAV 连接器
  按计划在 M4/M6 落地；
- MCP 调用仍不经 `NetworkPolicy`（白名单由 MCP 服务器自查——WebDAV 原型以
  `WEBDAV_ALLOWED_HOSTS` 落地）；统一出网治理见计划 M7；
- 升级前已存在的 `mcp__*` allow 规则（旧版 remember 产物）仍会按规则层命中；
  如需彻底逐次确认可在权限规则中手动清理；
- `mcp_oauth_tokens.json` 的 OAuth token 明文存储问题本次未动，留待后续。
