# Sage - 详细技术方案

**版本**: v1.0
**日期**: 2026-05-09
**状态**: 设计方案

---

## 目录

1. [项目概述](./technical/01-overview.md)
2. [系统架构](./technical/02-architecture.md)
3. [数据库设计](./technical/03-database.md)
4. [记忆系统](./technical/04-memory.md)
5. [Agent 引擎](./technical/05-agent.md)
6. [工具系统](./technical/06-tools.md)
7. [技能系统](./technical/07-skills.md)
8. [进化系统](./technical/08-evolution.md)
9. [前端设计](./technical/09-frontend.md)
10. [API 接口](./technical/10-api.md)
11. [目录结构](./technical/11-structure.md)
12. [实施计划](./technical/12-plan.md)

## 🪟 双轨分支（main + release/win7）

Sage 维护两条独立分支：

| 分支 | 目标平台 | 文档 |
|---|---|---|
| `main` | Win10+ / macOS / Linux | 本目录所有章节 |
| `release/win7` | **Windows 7 SP1 x64**（完全离线部署）| [`../../BRANCH_NOTES.md`](../../BRANCH_NOTES.md) |

设计 spec §2.3 "桌面：Tauri 2 + Win7 全兼容" 的实现已迁出 main，详见 [`superpowers/specs/2026-06-05-sage-quality-optimization-design.md`](./superpowers/specs/2026-06-05-sage-quality-optimization-design.md) §2.3 的实现状态注脚。

### 技术专题

- [15. 质量门禁](./technical/15-quality-gates.md) — CI / pre-commit / pre-push / 工具链版本
- [17. 前端质量](./technical/17-frontend-quality.md) — FSD 架构 / 测试覆盖 / a11y 状态
- [18. 六边形架构](./technical/18-hexagonal.md) — 五层职责 / 6 个 Protocol / 双轨策略 / import-linter 约束
- [19. ghm 外部计算集成](./technical/19-ghm-integration.md) — LLM 工具调用桥接 ghm CLI / ExecutableResolver / HTTP 升级预留

> 完整技术专题目录见 [`technical/README.md`](./technical/README.md)。

## 📚 docs/ 子目录总览

| 子目录 | 定位 | 维护规则 |
|---|---|---|
| [`technical/`](./technical/) | 核心技术文档(01-14 基础架构 + 15-166 横切关注点) | 新功能模块加章节,编号顺延 |
| [`user-manual/`](./user-manual/) | 终端用户操作指南 | 用户可见功能完成后加章节 |
| [`plans/`](./plans/) | **仅进行中的实施计划** | 功能完成后并入技术手册/用户手册并删除 |
| [`memory/`](./memory/) | 已完成特性的 mini-archive | 仅落档,新功能往 technical/user-manual 不归此 |
| [`superpowers/ideas/`](./superpowers/ideas/) | 暂不做的零散想法 | 不进 roadmap,不进 specs/ |
| [`superpowers/specs/`](./superpowers/specs/) | 设计 spec 归档 | 见同目录 README.md |
| [`philosophy/`](./philosophy/) | 哲学/反模式/决策框架 | 缓慢演化,极少更新 |
<<<<<<< HEAD
| [`verification/`](./verification/) | 9 大目标验证地图 | 见同目录 README.md |
=======
| [`verification/`](./verification/) | 9 大目标验证地图(g001-g009) | 见同目录 README.md |
>>>>>>> origin/main
| [`marketing/`](./marketing/) | 对外宣传物料(产品页 + 维护文档 + 内容审计报告) | 纯静态无构建,离线可看;维护规则见 [`marketing/README.md`](./marketing/README.md) |

> 维护规则来源:`feature-development.md`(项目根)。

---

## 核心技术参考

### Hermes Agent 参考点

| 模块       | Hermes 实现                               | Sage 实现           |
| ---------- | ----------------------------------------- | ------------------- |
| 会话存储   | SQLite + FTS5 (`hermes_state.py`)         | SQLite + FTS5       |
| 记忆管理   | `memory_manager.py`, `memory_provider.py` | 自研三层记忆        |
| 工具系统   | `toolsets.py`, `tools/registry.py`        | `tools/registry.py` |
| 技能系统   | `skills/` 目录, `skill_commands.py`       | `skills/` 目录      |
| Agent 核心 | `run_agent.py` (~12k LOC)                 | `agent.py`          |
| CLI        | `cli.py` (~11k LOC)                       | `cli.py`            |

### Chatbox 参考点

| 模块     | Chatbox 实现     | Sage 实现 |
| -------- | ---------------- | --------- |
| 桌面框架 | Electron         | Tauri 2.x（main）/ Tauri 1.6（release/win7）|
| 前端框架 | React 18         | React 18  |
| 构建工具 | electron-vite    | Vite      |
| 状态管理 | zustand          | zustand   |
| 会话管理 | `electron-store` | SQLite    |
| UI 组件  | 自研组件         | 参考+自研 |
| 多语言   | i18next          | i18next   |

---

## 文档索引

各模块详细设计请阅读对应章节文档。
