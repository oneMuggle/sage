---
title: 技能与 MCP
description: SKILL.md 技能、斜杠命令、技能生命周期与 MCP 接入。
---

# 技能与 MCP

## SKILL.md 技能

技能是兼容 [AgentSkills 开放规范](https://agentskills.io) 的 Markdown 描述文件：
每个技能一个目录（`~/.sage/skills/<name>/SKILL.md` + 可选 `scripts/`、`references/`、`assets/`、`templates/`）。

- 内置技能覆盖常用场景（如 paper-writing / report-writing）
- 技能可扩展、可共享：详见开发者文档 [SKILL.md 编写](../develop/skill-authoring)
- 提示词模板库与斜杠命令：在输入框 `/` 调用

## 技能生命周期

技能三态徽章：**active**（活跃）/ **stale**（久未使用）/ **archived**（已归档）。

- 手动归档与取消归档（保留技能目录）
- 归档 ≠ 删除：删除会移除技能目录，归档只是移出活跃面

## MCP 服务器

Sage 通过 [Model Context Protocol](https://modelcontextprotocol.io)（JSON-RPC 2.0 over stdio）
接入外部工具服务器：

- **设置 → MCP**：增删服务器、启用/禁用、看状态与故障报告
- 配置存 `mcp_servers.json`；敏感值（token 等）用系统级加密（SecretBox）落盘
- MCP 工具以 `mcp__` 前缀进入工具面，强制走审批，不自动信任
- 单个服务器失败不影响其它服务器，报告逐服务器状态

内置示例：drawio MCP 服务器（`packages/drawio-mcp-server`）。

接入与开发见 [MCP 服务器接入](../develop/mcp-server)。

## 全局规则

`~/.sage/SAGE.md` 全局规则 + 项目指令：约束代理行为的常驻提示，
在 设置 → 全局规则 中编辑。
