---
title: MCP 服务器接入
description: 多服务器架构、mcp_servers.json、凭据加密与权限。
---

# MCP 服务器接入

Sage 通过 [Model Context Protocol](https://modelcontextprotocol.io)（JSON-RPC 2.0 over stdio）
接入外部工具服务器。多服务器架构提供结构化配置、并行尽力发现、逐服务器故障隔离与降级报告。

## 配置：mcp_servers.json

用户配置位于 `$SAGE_USER_DATA_DIR/mcp_servers.json`（未设环境变量时回退
`backend/data/mcp_servers.json`）；与内置默认（drawio，仅当
`packages/drawio-mcp-server/dist/index.js` 存在时启用）**合并**，用户条目按 `name` 覆盖内置。

```json
{
  "version": 1,
  "servers": [
    {
      "name": "my-server",
      "command": "node",
      "args": ["path/to/server.js"],
      "env": { "API_TOKEN": "..." },
      "enabled": true,
      "required": false,
      "timeout_seconds": 30
    }
  ]
}
```

- `name`：slug（`^[a-z0-9_-]{1,64}$`）
- `required`：失败时进 `failed_required` 报告
- `timeout_seconds`：握手/响应超时（逐服务器）
- 文件缺失/损坏 → 用默认值 + WARNING，**启动绝不因 MCP 配置崩溃**

## 凭据安全

`env` 中的敏感值（token 等）落盘时经系统级 **SecretBox** 加密；IPC/API 返回自动脱敏，
不把明文 send 到前端。

## 权限模型

- MCP 工具以 `mcp__` 前缀进入工具面
- 运行时门禁（PermissionEnforcer）把 `mcp__` 类工具归为 `EXECUTE`：**强制审批、
  不记住、不自动信任**
- 单个服务器失败不影响其它服务器，状态逐服务器报告

## 管理面

**设置 → MCP** Tab（对应 `backend/api/mcp_routes.py` 的 REST 管理面）：增删、启停、
查看状态与故障报告。

## 写一个 MCP server

任何实现 MCP stdio 协议的服务器都能接。仓库内参考实现：

- `packages/drawio-mcp-server`（内置示例）
- 零依赖 stdlib WebDAV stdio MCP 原型（见技术专题 §233）

延伸：技术专题
[§34 MCP 多服务器管理](https://github.com/oneMuggle/sage/blob/main/docs/technical/34-mcp-multi-server.md) ·
[§233 WebDAV MCP 与凭据加密](https://github.com/oneMuggle/sage/blob/main/docs/technical/233-webdav-mcp-and-mcp-secrets.md)
