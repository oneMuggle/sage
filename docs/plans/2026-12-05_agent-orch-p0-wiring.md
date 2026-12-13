# 智能体调用展示与编排协作 P0 接线方案

> 日期：2026-12-05
> 分支：`feat/agent-orch-p0-wiring`
> 基线：`main` @ `259811c79`
> 来源：`/home/fz/project/agent` 8 项目四维调研（调用展示 / 编排协作 / 事实侦察 / 任务规划）的「第一批：正确性 + 接线」建议

## 1. 背景与目标

2026-12-05 对标调研发现：sage 的编排事件模型、事实账本、计划门禁骨架已基本齐全，但存在一批
「已实现未接线 / 有缺陷」的问题，影响并发正确性与展示完整性。本轮集中修复**第一批 8 项**，
不引入新架构：

1. 并发 run 的 lane 存储互相覆盖（`orch_lanes` 无 `run_id`、聊天子任务 lane id 无 run 前缀）。
2. `HeartbeatMonitor.check_heartbeats()` 秒/毫秒混用，永不触发。
3. LLM 运行中计划修订只回写 `plan_json`，不写 `orch_plan_revisions`。
4. 事实账本注入受 preflight 返回类型门控，preflight 失败时 planner 拿不到既有事实。
5. LaneCard 忽略 `task.step.*`，泳道卡片无工具/步骤时间线。
6. 通用工具卡不显示耗时（数据已在 store，未渲染）。
7. `run.plan.updated` 已解析但无 UI 落点。
8. 前端 `SubagentEventPhase` 缺后端已发的 `budget_extended`。

**目标**：以上 8 项全部修复并带测试；主分支 CI 绿；保持与 win7 的 cherry-pick 可行性。
**非目标**（第二批 / 第三批，本轮不做）：上游输出注入下游、运行期事实回写、失败自动恢复、
计划级 verify 阶段、SSE/NDJSON 统一投影、三阶段工具卡/展示档位、动态任务图 CAS、语义图侦察。

## 2. 涉及文件与模块

| 项目 | 文件 |
|---|---|
| B1 并发隔离 | `backend/data/migrations/v30_lane_run_id.py`（新增）、`backend/data/migrations/runner.py`、`backend/data/orch_lane_repo.py`、`backend/orchestration/models.py`、`backend/orchestration/lane_registry.py`、`backend/orchestration/chat_dispatcher.py`、`backend/orchestration/lane_recovery.py`、`backend/api/orchestration_router.py`、`src/shared/api/types/domainEntityTypes.ts`、`src/entities/orchestration/laneBoardStore.ts`、`backend/tests/unit/test_schema_migrations.py` |
| B2 心跳 | `backend/orchestration/heartbeat.py`、新增 `backend/tests/unit/test_heartbeat_units.py` |
| B3 修订落库 | `backend/orchestration/chat_dispatcher.py`、`backend/orchestration/plan_revisions.py`（只读复用）、新增/扩展 `backend/tests/unit/test_chat_dispatcher_plan_events.py` |
| B4 事实注入 | `backend/api/legacy_routes.py`、`backend/orchestration/fact_context.py`、新增 `backend/tests/unit/test_fact_context_injection.py` |
| B5 泳道步骤 | `src/entities/orchestration/laneBoardStore.ts`、`src/widgets/orchestration/LaneBoard.tsx`、`src/pages/Orchestration.tsx`（事件分发无需改，`task.step.*` 已命中 `task.` 前缀）、store 测试 |
| B6 工具耗时 | `src/widgets/chat/Message.tsx`、新增/扩展 Message 测试 |
| B7 计划演进 UI | `src/entities/orchestration/laneBoardStore.ts`、`src/widgets/orchestration/LaneBoard.tsx`、`src/pages/Orchestration.tsx`、store 测试 |
| B8 事件阶段 | `src/shared/api/types/chatAndEventTypes.ts`（及所有穷举 switch 的同步点） |

## 3. 技术方案

### B1 并发 run 隔离：`orch_lanes.run_id` + run 前缀 lane id

**存储**
- 迁移 v32：`ALTER TABLE orch_lanes ADD COLUMN run_id TEXT`（PRAGMA 检查列存在，幂等），
  新增索引 `idx_orch_lanes_by_run ON orch_lanes(run_id, task_id)`。
- 注意：上游 #3502 占用 **v30**（任务系统正确性），#3510 占用 **v31**（定时任务槽位账本），
  本迁移顺延为 **v32**；`test_schema_migrations.py` 的期望版本集合同步包含 30/31/32。

**模型 / 仓库**
- `Lane` dataclass 增加 `run_id: Optional[str] = None`（放在 `task_id` 之后，其余默认字段之前）。
- `OrchLaneRepository.create()` 写入 `run_id`；`_row_to_lane()` 读取 `row["run_id"]`
  （旧库行兼容：列缺失/值为 NULL → None）。
- 老表 `orchestration_lanes` 不动（Phase 5 才清理）。

**lane id 规则**
- `ChatDispatcher._lane_id_for(task_id) -> f"lane-{self.run_id}-{task_id}"`。
- `_run_subagent_impl` 构造 `Lane(run_id=self.run_id, lane_id=self._lane_id_for(state.task_id))`。
- 替换所有 `f"lane-{...}"` 直接拼接点：`_retain_worktree_for_acceptance`（`:1795`）、
  `_run_subagent_impl`（`:1819`）、`lane_ids` 汇总（`:2844`）、重试/取消路径（`:526` 一带，
  以实际上下文为准）。`task-{state.task_id}` 保持原样（`orch_tasks` 已是 `(run_id, task_id)` 复合主键；
  `TaskRegistry` 为 dispatcher 实例内对象，无跨 run 冲突）。
- `LaneRegistry.create_lane(task_id=...)` 的字符串构造路径保持随机 uuid id（API 直建/planner 路径），
  但增加可选 `run_id` 参数写入 Lane。

**恢复**
- `reconcile_orphaned_lanes`：优先用 `lane.run_id`；仅当为 None 时回退
  `_get_run_id_by_task_id`（兼容旧行）。`LIMIT 1` 查询只作为 legacy 兜底保留。

**API / 前端**
- `LaneOut` 增加 `run_id: Optional[str] = None`，`orchestration_router` 序列化补字段。
- `Lane` TS 类型增加 `run_id?: string | null`。
- `laneBoardStore.applyCanonicalEvent` 的 lane 解析改为 run 感知：
  `lane-${event.run_id}-${taskId}` 命中则用之，否则回退 `lane-${taskId}`（旧数据/API 直建）。
  抽 `resolveLaneId(lanes, event)` 纯函数便于单测。

**测试**
- 迁移：新库执行后 `PRAGMA table_info(orch_lanes)` 含 `run_id`；重复执行幂等。
- 仓库：create/get 往返保留 run_id；旧行（手写 INSERT 不带 run_id）读出 None。
- dispatcher：`_lane_id_for("t1")` 含 run_id；两个不同 run 的同名任务生成不同 lane id。
- 恢复：构造带 run_id 的 stalled lane，对账后直接定位 run，不依赖 task 反查。

### B2 心跳单位修复

- `check_heartbeats()` 改为 `now_ms = int(time.time() * 1000)`，`age = now_ms - last_ping_at`；
  阈值以毫秒比较：`age > self.dead_after * 1000` / `age > self.stalled_after * 1000`
  （构造参数文档明确为秒，保留对外语义）。
- 只改此函数；`LaneRegistry.get_stalled_lanes` 保持不变。
- 测试：构造 RUNNING lane，`last_ping_at` 分别设为 now-1s / now-10min / now-20min 与
  transport 断开，断言 HEALTHY / STALLED / TRANSPORT_DEAD 迁移及回调触发。

### B3 运行中计划修订落库

- `_persist_plan(self, reason: Optional[str] = None)`：写 `plan_json` 后调用
  `record_plan_revision(self.run_id, run.plan_json, reason=reason)`，返回 revision 号；
  修订写失败只记 warning（不阻断计划调整）。
- 三个调用点传原因：`update_pending_task` → `"llm_update:{task_id}"`；
  add / cancel 路径 → `"llm_add:{task_id}"` / `"llm_cancel:{task_id}"`（以实际函数为准）。
- `_publish_plan_updated` 的 revision 与修订表序号保持独立（事件 revision 为 dispatcher 内存计数，
  修订表为库内自增；两者不要求相等，不做强绑定）。
- 测试：dispatcher + 临时 DB，执行 add/update/cancel 后 `list_plan_revisions(run_id)` 行数递增，
  `reason` 含动作与 task_id，`plan` 可解析且包含最新 tasks。

### B4 事实注入无条件化

- `fact_context.py` 新增纯函数：
  `attach_fact_context(context: Optional[dict], session_id: Optional[str]) -> dict` ——
  `None`/非 dict → 空 dict；写入 `context["fact_context"] = load_fact_context(session_id)`；返回 dict。
- `legacy_routes.py` 规划路径重排：preflight 返回非 dict 时先归一化为 `{}`，
  `_scout_detail` 相应置 None；随后**无条件**调用 `attach_fact_context(...)`，
  再合并 `session_references` 与后续逻辑。
- 测试：mock `load_fact_context` 返回 `"- a.b = c"`，断言 `attach_fact_context(None, "s1")`
  返回 dict 且含该字段；断言不修改输入 dict 的无关字段（返回新 dict，保持不可变偏好）。

### B5 LaneCard 消费 `task.step.*`

- `laneBoardStore` 增加：
  ```ts
  export interface LaneStepView {
    step_id: string; name: string;
    status: 'running' | 'done' | 'failed';
    started_at: number; duration_ms?: number; preview?: string;
  }
  stepByLane: Record<string, LaneStepView[]>; // 每 lane 保留最近 5 条
  ```
- `applyCanonicalEvent` 先做 lane 解析（B1 的 `resolveLaneId`），再按事件类型分支：
  - `task.step.started`：push `{status:'running', name: payload.step_name, ...}`；
  - `task.step.completed/failed`：按 `step_id` 就地更新 status/duration_ms/preview；
  - 上限 5 条（FIFO 丢弃最旧）。
- `LaneBoard.tsx` LaneCard：`stepByLane[lane.lane_id]` 末条渲染一行
  `data-testid="lane-step"`：`🔧 name`（running 加脉冲点；failed 红色；done 显示耗时）。
- `Orchestration.tsx` 现有 `task.` 前缀分发已覆盖 `task.step.*`，无需改。
- 测试：store 单测（started→completed 更新、容量上限、run 前缀解析）；LaneBoard 组件测试
  （有步骤时出现 lane-step 且状态正确）。

### B6 通用工具卡耗时

- `Message.tsx` 通用工具卡头部（`ToolCallTitle` 之后）在 `tc.durationMs != null` 时渲染
  `data-testid="tool-duration"` 的小徽章（`1.2s` / `850ms` 格式）。
- 数据来源无需改：`chatStreamStore.appendOrUpdateToolCall` 已写入 `durationMs`（`:734-745`）。
- 测试：Message 组件渲染含 `durationMs` 的工具调用，断言徽章文本；无该字段时不渲染。

### B7 `run.plan.updated` UI 落点

- `laneBoardStore` 增加：
  ```ts
  planRevisionsByRun: Record<string, { revision: number; action?: string; updatedAt: number }>;
  ```
- `applyCanonicalEvent` 处理 `run.plan.updated`：从 `payload.revision` 与
  `payload.plan_change.action` 写入记录后返回（不参与 lane 状态投影）。
- `LaneCard` 接收 `planRevision?: number`（由 LaneBoard 按 `lane.run_id` 从 store 查），
  显示 `计划已调整 rev N` 徽章（`data-testid="lane-plan-revision"`，title 显示 action）；
  `lane.run_id` 为空（旧数据）时不显示。
- 测试：store 单测（事件写入 + 多个 run 隔离）；LaneBoard 组件测试（徽章出现）。

### B8 `budget_extended` 事件阶段

- `chatAndEventTypes.ts` 的 `SubagentEventPhase` 联合类型加 `'budget_extended'`。
- 检查所有对该 phase 的穷举 switch（grep `approval_resolved` / `SubagentEventPhase`）：
  有 exhaustive 检查的补分支；纯透传的无需改。
- `SubagentLivePanel` / 任务树行内文案已消费后端预拼 `live_step`，无需新渲染逻辑。
- 测试：类型检查（`npm run typecheck`）+ 现有 subagent 事件解析测试覆盖 phase 透传。

## 4. 实施步骤

- [x] **M1（B2）心跳单位修复**：写失败测试 → 改 `heartbeat.py` → 定向 pytest 绿。
- [x] **M2（B1 存储层）**：v30 迁移 + Lane/仓库 run_id + 迁移/仓库测试绿；同步
      `test_schema_migrations.py` 版本集合。
- [x] **M3（B1 接线层）**：dispatcher lane id run 前缀 + `_lane_id_for` + 恢复逻辑 + API/TS 类型
      + laneBoardStore run 感知解析；dispatcher/恢复/前端 store 测试绿。
- [x] **M4（B3）**：`_persist_plan(reason)` + 修订表写入 + 三调用点原因；修订测试绿。
- [x] **M5（B4）**：`attach_fact_context` + legacy_routes 重排；注入测试绿。
- [x] **M6（B8）**：前端 phase 联合类型 + exhaustive switch 同步；typecheck 绿。
- [x] **M7（B6）**：Message 通用卡耗时徽章 + 组件测试绿。
- [x] **M8（B7）**：laneBoardStore 计划修订记录 + LaneCard 徽章 + 测试绿。
- [x] **M9（B5）**：laneBoardStore 步骤投影 + LaneCard 步骤行 + 测试绿。
- [x] **M10 收口**：定向测试 → 后端全量 unit → 前端全量 vitest → `tsc --noEmit` →
      `npm run lint` → `ruff check` → `node scripts/architecture-check.mjs`（必要时按实值更新
      `architecture-baseline.json`）→ 提交 → 推送 → PR。
- [ ] **M11（本会话外）**：main PR 合并后 cherry-pick 到 `release/win7`，按 py38 兼容扫描与
      pydantic shim 规则适配，另开 win7 PR。

## 5. 测试与验证

- 后端环境：`/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`。
- 前端：`npm run test:run -- <focused files>`，收口跑全量；`npm run typecheck`；`npm run lint`。
- 迁移：新库 + 已存在旧库两条路径（幂等重跑）。
- 前端字体门禁：只用既有 token（`text-ui-xs` 等），不使用硬编码 `text-[10px]`。
- 架构棘轮：新增行数可能推高 `chat_dispatcher.py` / `legacy_routes.py` / 前端 store 基线；
  CI 红时按合并后文件实值更新 baseline（两分支各自独立实值）。
- 测试工件：跑 `test_orch_routes.py` 会在 repo 生成 `docs/plans/orch-confirm-test-plan.md`，
  提交前清理。

## 6. 风险与依赖

| 风险 | 缓解 |
|---|---|
| 迁移版本与 PR #3502（可能占用 v30）冲突 | 合入前检查 main 最新迁移号；被占用则顺延 v31 并改测试集合 |
| lane id 格式变化影响前端/其他消费者 | 前端 run 感知解析 + 旧格式回退；全仓 grep `lane-` 检查调用点 |
| `_persist_plan` 增加修订写入放大写库频率 | 仅在计划真实变更时调用（既有调用点），失败降级 warning |
| 事实注入位置重排破坏既有 preflight 语义 | 保持 `_scout_detail` 剥离与 complexity 提取顺序；只把 fact_context 移出条件分支 |
| 架构棘轮红线 | 收口时运行 `architecture-check`，按实值更新 baseline |
| win7 cherry-pick | 新增代码全部走 py38 兼容子集（禁用 PEP 585 赋值注解），迁移文件无三方依赖 |
| 并发会话共享 worktree 环境 | 本轮只用本 worktree；不向共享 `sage-backend` 环境安装新依赖 |

## 7. 验收标准

1. 8 项均带自动化测试，定向与全量测试通过。
2. 两个不同 run 的同名任务（`t1`）产生不同 lane id，`orch_lanes` 各存一行互不覆盖；
   崩溃恢复按 run_id 精确定位。
3. 运行中计划修订在 `GET /orch/runs/{run_id}/plan/revisions`（既有端点）可见。
4. preflight 返回 None 时 planner context 仍带 `fact_context`。
5. 编排页 LaneCard 能看到最近步骤；计划调整后出现修订徽章；聊天工具卡显示耗时。
6. CI 全绿后创建 PR；合入后按双分支规则同步 win7。
