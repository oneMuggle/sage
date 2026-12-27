# 科研流水线与智能体能力整合（工具面 + 对话化）

> 2026-12-08 feat/research-pipeline-agent-bridge。计划文档：
> `docs/plans/2026-12-08_research-pipeline-agent-bridge.md`。

## 背景

科研流水线（`backend/research_pipeline/`，9 阶段状态机 + checkpoint + 产物链）
此前是一个以 REST + 独立工作区为中心的平行栈：

- 智能体侧（`orchestration/`、`tools/`、`scheduler/`）对它零感知——
  没有工具能查询或推进流水线，任务中心/事件总线也看不到它；
- 工作区侧唯一 agentic 环节（文献阶段的 LLM 步骤）靠「复制执行指令」，
  用户需手工把指令搬到别处的对话里执行。

本特性做两件事：把流水线变成智能体的一等工具；把文献阶段的复制粘贴断点
升级为一键「在对话中执行」。

## 一、`research_pipeline` 一等工具

新文件 `backend/tools/research_pipeline_tool.py`，与 `literature_pipeline`
对仗的单一工具、多 action 形态。

| action | 语义 | 备注 |
|---|---|---|
| `status` | 查询当前阶段/checkpoint/next_stage_hint | 未初始化返回 `initialized:false`，便于智能体决定是否 `init` |
| `init` | 初始化流水线（幂等） | 已存在返回 `created:false` |
| `confirm` | 确认当前阶段 checkpoint | decision/note 透传；代表用户决策 |
| `skip` | 跳过 checkpoint | reason 必填；MANDATORY 阶段（完整性/审稿）拒绝 |
| `advance` | 推进阶段 | `target_stage` 优先，否则 `get_next_stage(decision/integrity_passed)` 推断 |
| `artifacts` | 列出产物链 | 可按 `stage` 过滤 |
| `record_artifact` | 登记产物 | `validate_stage_kind` 按阶段 handoff 白名单校验 |

**数据面**：直接构造 `PipelineStateRepository` / `PipelineArtifactRepository`
（`backend/data/database.py` 的 `get_database()` 单例），`ensure_schema()` 幂等建表。
与 REST 路由同库同表：智能体在对话里 `confirm/advance`，工作区刷新后立即看到；
反向亦然。四个写动作（`init/confirm/skip/advance`）与 REST 端点都走
`PipelineStateRepository.mutate()` —— 单一 `BEGIN IMMEDIATE` 事务内**重读-校验-落库**
（`_get_with_conn` / `_save_with_conn` 共用连接），REST 与工具并发时不会丢更新；
`init` 以「已存在则原样返回」实现幂等，不会覆盖并发推进后的新状态。

**project_id 解析**：显式参数优先；缺省回退
`backend.services.virtual_fs.current_project_id()`（会话 workspace 绑定 →
`projects` 表路径反查，与工作区 `activeProjectId` 同源）。显式值与会话绑定项目
不一致时拒绝（`project_scope_violation`），防止会话内越权操作其他项目的流水线；
两者都拿不到时返回 `project_id_unavailable`。

**风险与可见性**：

- 类级 `risk = RiskClass.WRITE_LOCAL`；`permissions.py` 显式映射
  `ToolCapability.WRITE`（与 `literature_pipeline` 同面，走审批）；
- 仅 primary（coordinator）种子可见，子代理白名单不纳入；
- 工具描述与技能文档都写明「confirm/skip 代表用户决策，仅在用户明确要求时调用」。

### 注册链（六处 + 一致性测试）

| 位置 | 变更 |
|---|---|
| `backend/tools/__init__.py` | 懒加载映射 + `__all__` |
| `backend/tools/tool_bundles.py` | `_install_research_pipeline` + BUNDLES（literature 之后、off_peak 之前） |
| `backend/domain/tool_names.py` | `RESEARCH_PIPELINE_TOOLS` + 全量并集 + `__all__` |
| `backend/tools/permissions.py` | `WRITE` 能力映射 |
| `backend/agents/profiles.py` | primary 种子；同步 `architecture-baseline.json` 补账 |
| `backend/tests/unit/*` | bundle 快照/数量、risk 验收表、专家能力包漂移排除集 |

## 二、文献阶段「在对话中执行」

`LiteratureStage` 抽出 `buildInstruction()`，新增 `handleRunInChat`：

1. `projectApi.createSession(activeProjectId)` 创建绑定同一项目工作区的会话；
2. `useStore.getState()` 写回 `addSession` + `setCurrentSessionId`（侧栏即时可见，
   与 Welcome 页 2026-11-19 实时排序修复同模式）；
3. `navigate('/chat', { state: { pendingMessage: instruction } })` 走 Chat 页既有的
   pendingMessage 自动发送通道（`Chat.tsx` 285-484）。

`RunsPanel` 的 llm_step 区并排展示「在对话中执行」（主按钮）与
「复制执行指令」（兜底）；会话创建失败就地显示错误。

## 三、技能文档桥接

- `research-project`：allowed-tools 增补 `research_pipeline literature_pipeline`，
  新增「与科研工作区联动」段（状态查询 / 用户确认后 confirm+advance /
  文献走 literature_pipeline / 产物登记）；
- `research-ideation`：收敛出 RQ Brief 后可登记 `rq_brief` 产物，advance 不由对话代做；
- `literature-research`：原文已全面覆盖 `literature_pipeline`，未改动。

## 边界与未做事项

- **不封装 `integrity-check`**：需要异步 LLM judge 装配，留待写作/审稿 agent 化批次；
- **不接入任务中心**：流水线推进仍是请求内同步操作，Job 化与中断续跑另行立项；
- **不统一调研链路**：`scout_deep`（WikiResearch）、`literature` 内核、
  `research_pipeline` 文献阶段的来源/事实池统一属跨模块协议设计；
- **写作/审稿仍为单发 LLM 补全**：工具循环与检索接地是后续批次的核心目标。
