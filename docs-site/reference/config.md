---
title: 配置参考
description: 环境变量、端口与设置分组速查。
---

# 配置参考

## .env（模板：仓库根 `.env.example`）

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `LLM_API_KEY` | LLM API 密钥 | — |
| `LLM_BASE_URL` | OpenAI 兼容接口基础 URL | `https://api.openai.com/v1` |
| `LLM_MODEL` | 模型名称 | — |
| `LLM_PROVIDER` | 提供商类型：`openai` / `claude` / `ollama` / `custom` | `openai` |
| `PYTHON_PATH` | Python 可执行文件路径（留空用系统默认） | 空 |
| `PYTHON_BACKEND_PORT` | 后端监听端口 | `8765` |
| `LOG_LEVEL` | `debug` / `info` / `warning` / `error` | `info` |

## 运行与环境变量

| 变量 | 说明 |
| --- | --- |
| `VITE_DEV_PORT` | 前端 Vite 端口（默认 1420；worktree 自动分配） |
| `SAGE_LOCAL_AUTH_TOKEN` | 本地授权 token（SKIP_BACKEND 模式下前后端须一致） |
| `SAGE_SKIP_BACKEND` | 跳过 Electron 自启后端（调试用，`1` 开启） |
| `SAGE_PYTHON` | 显式指定后端 Python 解释器（Linux 开发推荐） |
| `SAGE_HOME` / `SAGE_USER_DATA_DIR` | 用户数据目录（默认 `~/.sage`；安装时可选） |
| `SAGE_BACKEND_HOST` | 后端监听地址（服务器化部署） |
| `SAGE_DOCTOR_ON_START` | `false` 跳过启动时自动 doctor |
| `SAGE_LLM_TOTAL_TIMEOUT_S` | LLM 总超时秒数 |
| `SAGE_BROWSER_PATH` / `SAGE_FIREFOX_PATH` | 指定浏览器可执行路径 |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_ALLOWED_CHAT_IDS` | Telegram 网关（见[远程网关](../guide/remote)） |
| `SAGE_GW_HISTORY_TOKEN_BUDGET` | 网关对话历史 token 预算 |

## 端口

| 服务 | 端口 |
| --- | --- |
| 前端（Vite） | 1420 |
| 后端（FastAPI） | 8765 |

## 设置页分组（设置 → 7 组 17 tab）

| 分组 | Tab |
| --- | --- |
| 基础 | 基础 |
| 模型与服务 | 端点 / 模型 / 更新源 |
| 智能体 | 编排、权限与工具、MCP、插件与技能、全局规则 |
| 记忆与知识 | 记忆、Zotero 文献库 |
| 网络与远程 | 网络、远程工作区 |
| 使用与维护 | 使用统计、更新 |
| 诊断与实验 | 运行环境与诊断、进化、Harness、审计导出 |

`Ctrl+K`（macOS `Cmd+K`）搜索设置项；修改过的行可"恢复默认"。
详见用户手册 [设置治理与生效说明](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/20-settings.md)。
