# Sage 设计 Spec 归档

> 本目录收录 Sage 各功能/阶段的**设计 spec**。功能实施后,spec 保留作为"设计 vs 实际"对比基线。

## 目录定位

- **功能**: 设计阶段的取舍/方案讨论
- **状态**: 即使对应功能已实现,spec 不删除
- **可参考价值**: 对比"设计预期"与"实现实际"的偏差,作为未来重构的参考

## 归档策略

| 阶段 | 操作 |
|---|---|
| spec 阶段 | spec 写入本目录,标 `状态: 设计中` |
| 实施完成 | spec 状态改为 `状态: 已实施`,**保留在本目录** |
| 实施内容并入 docs/ | spec 仍保留;同时新章节并入 `docs/technical/` 或 `docs/user-manual/` 主目录 |

## 章节目录

| 日期 | 标题 | 一句话简介 |
|---|---|---|
| 2026-06-04 | [LLM Pipeline Tool System Design](./2026-06-04-llm-pipeline-tool-system-design.md) | Sage LLM 链路打通 + 工具系统设计 |
| 2026-06-05 | [Sage 质量优化 Design](./2026-06-05-sage-quality-optimization-design.md) | Sage 全栈质量优化设计 |
| 2026-06-22 | [localStorage → Backend Design](./2026-06-22-localstorage-to-backend-design.md) | localStorage 配置存储迁移至后端 SQLite 设计 |
| 2026-06-23 | [Win7 LTS Release Workflow Design](./2026-06-23-win7-lts-release-workflow-design.md) | 双轨 release 工作流（main → Win10+ & release/win7 → Win7 LTS） |
| 2026-06-25 | [aionui-inspired UI Design](./2026-06-25-aionui-inspired-ui-design.md) | Sage AionUi 借鉴方案 — 设计文档 |
| 2026-06-27 | [LLM Wiki Folder Picker Design](./2026-06-27-llm-wiki-folder-picker-design.md) | LLM Wiki 项目创建/打开：原生文件夹选择器 |
| 2026-06-29 | [agentskills.io Spec Conformance Design](./2026-06-29-agentskills-io-spec-conformance-design.md) | AgentSkills.io Spec Conformance Design |
| 2026-06-30 | [Skills Management Delete/Hot-Reload Design](./2026-06-30-skills-management-delete-hotreload-design.md) | Skills 管理: 删除 + 热重载设计 |
| 2026-07-01 | [Skills Load New Design](./2026-07-01-skills-load-new-design.md) | Skills 加载新技能 — Design Spec |
| 2026-07-02 | [Electron Logging Design](./2026-07-02-electron-logging-design.md) | Electron 桌面日志 — Design Spec |
| 2026-07-06 | [Sage Release Tiers Design](./2026-07-06-sage-release-tiers-design.md) | Sage 版本生命周期分级（alpha → beta → preview → stable） |
| 2026-07-08 | [Wiki Streaming Design](./2026-07-08-wiki-streaming-design.md) | Sage LLM Wiki — 流式聊天/摄取接入设计 |
| 2026-07-10 | [Release Branch Strategy Design](./2026-07-10-release-branch-strategy-design.md) | Sage Release Branch 策略（稳定化分支 + 下游消费镜像） |
| 2026-07-17 | [Docs Cleanup Design](./2026-07-17-docs-cleanup-design.md) | Sage 文档整理 (Docs Cleanup) — 设计 Spec |
| 2026-07-22 | [Settings Schema Canonicalization Design](./2026-07-22-settings-schema-canonicalization-design.md) | Settings snake_case ↔ camelCase 边界规范化设计 |
| 2026-07-23 | [Chat-native Office CRUD Design](./2026-07-23-office-chat-native-crud-design.md) | Office M0–M5 的 Chat-native 产品与安全基线 |
| 2026-07-23 | [Office Phase 1 Hardening Design](./2026-07-23-office-phase1-hardening-design.md) | 已 superseded 的独立 Office 加固设计 |
| 2026-07-24 | [Office M1–M2 Chat-Read Design](./2026-07-24-office-m1-m2-chat-read-design.md) | 已实施的 `@` Office 摘要注入子集 |
| 2026-07-24 | [Office Staging Sweep Design](./2026-07-24-office-staging-sweep-design.md) | Workspace staging orphan sweep 设计 |
| 2026-07-25 | [Office M1–M2 Completion Design](./2026-07-25-office-m1-m2-completion-design.md) | 完整 session Workspace、Office list/read tools 与跨进程 E2E 设计 |
| 2026-08-02 | [记忆提取异步化 Design](./2026-08-02-memory-extraction-async-design.md) | hex + legacy 记忆提取脱离聊天响应关键路径 |
| 2026-08-02 | [Skill Curator 生命周期 Design](./2026-08-02-skill-curator-lifecycle-design.md) | 技能 active/stale/archived 三态（读时算）+ 软归档动作 |
| 2026-08-10 | [Storage Adapter asyncio.to_thread Design](./2026-08-10-storage-adapter-to-thread-design.md) | 存储适配器同步 SQLite 写 offload 到线程池，共享 SQLite 锁 |
| 2026-08-11 | [Chat-Native Multi-Agent Orchestration Design](./2026-08-11-multi-agent-orchestration-design.md) | 聊天链路多 agent 编排：计划先行 + conductor 驱动 + 双失败模式门 |
| 2026-08-20 | [Win7 Memory Manager Initialization and SSL Fix](./2026-08-20-win7-memory-manager-init-design.md) | memory tool 注入、Win7 certifi 打包与 SSL CA bootstrap |
| 2026-08-23 | [Win7 与主分支平台能力修复](./2026-08-23-win7-parity-platform-fixes-design.md) | 修复记忆、流式 UI、LM Studio、工具、Office、知识库、摘要、时区与工作区设置 |
| 2026-09-02 | [内网 Web 访问设计](./2026-09-02-intranet-web-access-design.md) | 网络模式门禁（online/intranet/offline）+ 域名白名单 + HTML 正文抽取 + 流式下载工具 |
| 2026-10-27 | [Skill 智能沉淀与技能体系全栈优化设计](./2026-10-27-skill-intelligent-consolidation-design.md) | 主动提示 + 语义匹配 + 执行链路统一 + 编辑器 + 市场 + 门控可视化，覆盖 14 个技能体系缺口 |
| 2026-11-09 | [侧边栏任务中心 Design](./2026-11-09-sidebar-task-center-design.md) | 闲时目标/后台任务/待办/定时任务六源聚合到侧边栏 + `/tasks` 页面；删除浮动胶囊，补目标完成通知（状态：已实施） |
| 2026-11-28 | [文献站点知识沉淀与 HTTP 快路径 Design](./2026-11-28-literature-site-knowledge-and-http-fastpath-design.md) | profile `notes[]`/`backends[]` 结构化站点经验 + `references/` 接线 + 下载 HTTP 快路径与合规闸门 |
| 2026-11-28 | [文献流水线内核 Design](./2026-11-28-literature-pipeline-kernel-design.md) | 迁移 ResearchStudio 的 next 导航器 + 质量契约 + 有界恢复；把已有 `backend/literature/` 暴露为一等工具 |

## 与其他目录关系

| 目录 | 定位 |
|---|---|
| [`docs/plans/`](../../plans/) | **进行中**的实施计划。功能完成后并入主目录并删除(规则见 `feature-development.md`) |
| [`docs/technical/`](../../technical/) | 已归档的**横切关注点**技术文档 |
| [`docs/user-manual/`](../../user-manual/) | 终端用户操作指南 |
| [`docs/superpowers/ideas/`](../ideas/) | 暂不做的零散想法 |
| [`docs/superpowers/plans/`](../plans/) | 历史执行计划和过渡期 active plan；以文件内状态与 merged/superseded 说明为准 |

> 维护规则来源:`feature-development.md`(项目根)。