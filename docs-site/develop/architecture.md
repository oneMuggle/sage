---
title: 架构总览
description: 三层架构、仓库结构、关键约束与双分支发布。
---

# 架构总览

## 三层架构

```
┌──────────────────────────────────────────────────────────────┐
│  桌面客户端   Electron 21 + React 18 + Vite 7 (src/, electron/) │
│  · FSD 分层前端  · preload IPC 白名单  · 自动更新  · 托盘        │
├──────────────────────────────────────────────────────────────┤
│  Python 后端  FastAPI (backend/)  —— 六边形架构                 │
│  · Agent 编排 / 子代理  · 工具注册表 + 权限  · 技能 (SKILL.md)     │
│  · 记忆系统 (工作/情景/语义 + 观察层/实体图)  · Office 引擎        │
│  · MCP 客户端  · 消息网关 (Telegram)  · 调度器  · 自演化 (人审批)  │
├──────────────────────────────────────────────────────────────┤
│  数据层  SQLite (会话/记忆/审计) + sqlite-vec (向量) —— 全部本地   │
│  · 本地 embedding：ONNX bge-small-zh-v1.5 (512 维) / Hash (256 维) │
└──────────────────────────────────────────────────────────────┘
```

## 仓库目录

| 目录 | 内容 |
| --- | --- |
| `src/` | React 渲染层（`app / pages / widgets / features / entities / shared`，FSD 分层） |
| `electron/` | 主进程：后端启动与守护、更新管理、IPC、日志、托盘 |
| `backend/` | Python 后端：`agents / tools / skills / memory / office / mcp / gateway / orchestration / research_pipeline …` |
| `packages/` | `sage-core`、`drawio-mcp-server` |
| `services/rag-service` · `extension/wiki-clipper` | 独立 RAG 服务 · 浏览器剪藏扩展 |
| `docs/` | 核心设计（01–14）、技术专题（`technical/`）、用户手册（`user-manual/`）、进行中计划（`plans/`） |
| `docs-site/` | 本站源码（VitePress） |
| `tests/` · `e2e/` · `backend/tests/` | Vitest / Playwright（stub & live）/ pytest |

## 关键约束

- **FSD 边界**：`app > pages > widgets > features > entities > shared`，下层不可 import 上层（lint error 拦）
- **六边形架构**：`backend/` 以 Protocol + 构造注入隔离外部世界（import-linter 约束）
- **IPC 白名单**：渲染进程只能走 preload 暴露的白名单通道
- **本地授权**：后端是 `LocalAuthMiddleware` 守护的本地服务（默认 8765），非公开请求带
  `Authorization: Bearer $SAGE_LOCAL_AUTH_TOKEN`；正常模式由 Electron 注入随机 token
- **端口约定**：前端 Vite 1420、后端 8765（`VITE_DEV_PORT` / `PYTHON_BACKEND_PORT` 可覆盖）

## 双分支发布

| 分支 | 目标 | 技术栈 |
| --- | --- | --- |
| `main` | Win10+ / macOS / Linux | Electron 21.4.4 + Python 3.11+ / pydantic 2.x |
| `release/win7` | Windows 7 SP1 x64（完全离线，EOL 2027-12-13） | Electron 21.4.4（冻结）+ Python 3.8 / pydantic 1.x |

两分支**长期共存**：功能同步用 **cherry-pick**（禁止 merge win7 → main，禁止删除 win7 分支）；
依赖版本各自钉死（`requirements.txt` vs `requirements-py38.txt`）。

延伸：技术专题 [§02 系统架构](https://github.com/oneMuggle/sage/blob/main/docs/technical/02-architecture.md) ·
[§18 六边形架构](https://github.com/oneMuggle/sage/blob/main/docs/technical/18-hexagonal.md)
