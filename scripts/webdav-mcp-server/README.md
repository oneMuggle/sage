# WebDAV MCP 服务器原型（Sage 内网服务器化计划 · M1）

把内网 WebDAV 云盘以 MCP 工具暴露给 Sage 的**零依赖** stdio 服务器（仅 Python 标准库）。
作为计划 §5.6 的 P0 验证路径，用于在接入原生 WebDAV 连接器（P2）之前快速打通
「列出 → 读取 → 搜索 → 引用」闭环。

## 工具

| 工具 | 说明 | 协议 |
|---|---|---|
| `webdav_list` | 列目录（排除自身条目；目录在前按名排序；上限 500 条） | PROPFIND Depth: 1 |
| `webdav_stat` | 单条目元数据（size / etag / modified / is_dir） | PROPFIND Depth: 0 |
| `webdav_read` | 读取文本文件（默认上限 256 KiB，超出截断并标注 `truncated`） | GET |

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `WEBDAV_BASE_URL` | 必填 | 云盘根地址（如 `https://nas.internal/dav/`） |
| `WEBDAV_USERNAME` / `WEBDAV_PASSWORD` | — | Basic 认证（成对） |
| `WEBDAV_BEARER_TOKEN` | — | Bearer 令牌（与 Basic 二选一，Bearer 优先） |
| `WEBDAV_VERIFY_TLS` | `1` | 校验证书；内网自签证书设 `0` |
| `WEBDAV_TIMEOUT` | `30` | 单请求超时（秒） |
| `WEBDAV_MAX_READ_BYTES` | `262144` | `webdav_read` 单次读取上限 |
| `WEBDAV_ALLOWED_HOSTS` | `WEBDAV_BASE_URL` 的 host | 逗号分隔 host 白名单；重定向目标同样受此约束 |

配置缺失/非法时进程以退出码 1 结束并在 stderr 给出原因（Sage MCP 池会将其
标记为 FAILED 并在状态里显示 stderr 尾部）。`WEBDAV_ALLOWED_HOSTS` 条目允许带端口
（自动剥离），但必须包含 `WEBDAV_BASE_URL` 的 host，否则启动即报配置错误。

> 超时提示：`WEBDAV_TIMEOUT` 默认 30s，与 Sage `McpClient` 默认
> `timeout_seconds=30` 相同；慢链路请把 MCP 服务器配置里的 `timeout_seconds`
> 调大（如 60）以避免与服务端超时赛跑。

## 在 Sage 中接入

设置 → MCP → 添加服务器（或 `POST /api/v1/mcp/servers`）：

```json
{
  "name": "webdav",
  "command": "python3",
  "args": ["/opt/sage/scripts/webdav-mcp-server/server.py"],
  "env": {
    "WEBDAV_BASE_URL": "https://nas.internal/dav/",
    "WEBDAV_USERNAME": "readonly-user",
    "WEBDAV_PASSWORD": "<密码>"
  },
  "timeout_seconds": 60
}
```

- 工具在 LLM 侧以 `mcp__webdav__webdav_list` / `mcp__webdav__webdav_stat` /
  `mcp__webdav__webdav_read` 出现；
- `command` 建议填 Sage 后端解释器的绝对路径；Windows 上系统通常没有 `python3`，
  请用 `python` 或解释器绝对路径；
- `env` 中的敏感值（键名含 `key/token/secret/password/auth/...`）在 Sage 落盘时
  经 SecretBox 加密（`enc:` 前缀），读路径透明解密；
- MCP 工具在权限引擎按外部执行面（EXECUTE）门禁：read_only 拒绝、默认模式逐次
  审批（不支持"记住"、不自动信任），full_access 放行。

## 安全约束（服务器内部自查）

- 路径只接受云盘内相对路径：拒绝 `..`、NUL、反斜杠；逐段百分号编码后拼到
  `WEBDAV_BASE_URL` 下；
- host 白名单同时约束初始请求与 3xx 重定向目标（防重定向逃逸）；
- `WEBDAV_MAX_READ_BYTES` 限制单次读取；`WEBDAV_VERIFY_TLS=0` 时仅在显式配置
  时关闭证书校验（内网自签场景）；
- 同 host 的 http→https 重定向按跨 origin 处理会丢弃 Authorization——若网关
  发生协议升级，请直接把 `WEBDAV_BASE_URL` 配成 `https://`。

## 测试

- `backend/tests/unit/test_webdav_mcp_server.py`：路径/白名单/XML 解析单测 +
  用 `backend.mcp.client.McpClient` 对本地假 WebDAV 服务做实协议集成测试。

## 边界（原型范围）

- 只读（list/stat/read），不含 PUT/MOVE/DELETE/搜索；
- 不做增量缓存/索引（与知识库索引管线的整合在 M2/M4 的计划内）；
- 大目录深度只支持 1（列一层）。
