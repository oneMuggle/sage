# P1-3 阻塞原因枚举（WaitReason）

> 日期：2026-12-10
> 分支：`feat/agent-orch-round3-p1-wait-reason`（worktree `.worktrees/feat-agent-orch-round3-p1-wait-reason`）
> 来源：第三轮对标 P1（记忆 `sage-agent-orch-survey-round3-2026-12-08`）。参照 minimax `firstGoalBlocker` 有序阻塞原因与 wait reason 词表（questionnaire/permission/plan/required_background/verification/unknown）。

## 1. 背景

编排等待状态此前只有自由文本 `reason`（如 `awaiting_subagent_approval`），前端只能按事件类型显示「等待审批 / 等待输入」；依赖等待（排队任务等上游）完全没有表达。用户无法一致回答「这个任务在等谁」。

## 2. 目标

- 后端新增 `WaitReason` 枚举：approval / questionnaire / plan_confirm / dependency / owner_stop / verification / infra / unknown。
- `task.waiting_input` / `task.waiting_approval` payload 增加 `wait_reason`（保留自由文本 `reason`）：审批 → approval，子代理提问 → questionnaire。
- 快照 `TaskSummary.wait_reason` 随等待事件写入、离开等待态清除；前端 `runControlStore` 同步映射。
- 前端统一文案：`waitReasonLabel()`；任务树/任务详情显示「等待依赖: t1、t2」（queued + 未终态依赖，前端推导）；EventTimeline 的 waiting 行显示原因标签。

不做：plan_confirm / owner_stop / verification / infra 的事件生产端接线（枚举先行，按需接线）；跨 run 等待原因聚合。

## 3. 实现

- `backend/domain/orch_events.py`：`WaitReason` 枚举；`TaskSummary.wait_reason` + `to_dict`。
- `backend/orchestration/subagent_events.py`：审批/提问两个 waiting 事件 payload 增 `wait_reason`。
- `backend/orchestration/snapshot_store.py`：`_TaskSnapshot.wait_reason`；waiting 事件写入、非 waiting 任务事件清除；快照导出。
- 前端：`src/shared/lib/waitReason.ts`（标签 + 归一化）；`TaskStatusEvent`/`TaskSummary` 类型；`runControlStore` 映射；`TaskTreeSection` 依赖等待徽章；`TaskDetailView` 等待原因行；`EventTimeline` waiting 行标签。
- 测试：后端 subagent_events payload、snapshot 写入/清除；前端 helper、任务树依赖徽章、store 映射。

## 4. 步骤

- [x] 后端枚举 + 事件 payload + 快照导出
- [x] 前端标签 helper + 类型 + store 映射
- [x] 任务树/详情/时间线展示（评审 HIGH 修复：详情等待原因改读 canonical 快照）
- [x] 后端与前端测试（含 step 事件保留 / 快照来源 / 回看透传）
- [x] ruff / py38 / 架构棘轮 / tsc / prettier
- [x] 代码评审（WARNING：1 HIGH + 2 MEDIUM 已修复）
- [ ] main PR + win7 同步

## 5. 风险

| 风险 | 应对 |
| --- | --- |
| 旧后端无 wait_reason | 可选字段；缺少时回退既有状态文案 |
| 依赖等待判断口径 | 与既有 `depends_on` 语义一致：done/failed/cancelled/skipped 视为终态 |
| 枚举与前端漂移 | 两端同名枚举 + 未知值归一化为 unknown（显示「等待中」） |
