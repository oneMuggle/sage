# 智能体编排体验与架构（第三批 P2）方案

> 日期：2026-12-05
> 分支：`feat/agent-orch-p2-experience`
> 基线：`origin/main` @ `7098ed9bd`
> 来源：`/home/fz/project/agent` 8 项目四维调研的「第三批：体验与架构」建议（已剔除已有能力与不建议照搬项）

## 1. 背景与目标

前两批补齐了正确性与执行闭环。第三批聚焦**展示细节与并发/传输架构**的
可落地子集。核对现状后已排除重复建设：展示档位（detail/trace/result 三档 +
message/session/global 覆盖）与需求澄清（preflight QuestionGate + ask_user
工具）均已存在；语义图侦察与可插拔 subagent provider 留待有产品需求时另行
立项（遵循调研的「不建议照搬」结论）。

## 2. 范围

| 项目 | 文件 |
|---|---|
| D1 通用工具卡运行态 | `src/widgets/chat/Message.tsx`、`Message.toolDuration.test.tsx`（扩展） |
| D2 委派 fan-out 聚合 | `src/widgets/chat/SubagentLivePanel.tsx` + 测试 |
| A1 计划修订 CAS | `backend/api/orchestration_plans_router.py`、`src/shared/api/orchRunClient.ts`、`src/components/PlanCard.tsx`、`src/pages/chat/PlanApprovalBar.tsx`、后端/前端测试 |
| A2 事件订阅统一（SSE/NDJSON） | `src/shared/api/orchEventStream.ts`、`useOrchEventSubscription.ts`、`Orchestration.tsx`、新增 SSE 测试 |

**明确不做**：展示档位（已存在）、需求澄清（已存在）、语义图侦察、外部
subagent provider、NDJSON 服务端重写（SSE 端点已存在，仅补前端消费与回退）。

## 3. 技术方案

### D1 通用工具卡运行态

- `Message.tsx` 通用工具卡头部增加状态图标：`inferToolStatus(tc)` →
  running 用 `Loader2` 旋转 + `运行中` title；success 用 `CheckCircle2`；
  error 用 `XCircle`。`data-testid="tool-status"`，error 文本色。
- 不引入新的后端字段；既有 `durationMs` 徽章保持。
- 测试：running（无 result）显示 spinner；success/error 图标随 result 变化。

### D2 委派 fan-out 聚合

- `SubagentLivePanel` 把运行中行按 `agent_id` 聚合：
  - 头部文案改为「子代理实时执行（N 个运行中 · M 个 agent）」；
  - 每个 agent 一个分组行（`data-testid="subagent-live-agent-group"`）：色点 +
    agent 名 + `×N` 计数 + 该组最新 `liveStep`；
  - 分组内保留逐任务明细行（现有 `agent-dot` 测试不变），展开状态沿用现有
    collapsed 开关。
- 仅前端，不改事件模型。测试：多 agent/多任务分组计数与最新步骤。

### A1 计划修订 CAS（compare-and-swap）

- `PlanUpdateRequest` 增加可选 `expected_revision: int | None`。
- `update_plan`：
  - 读取当前 `plan_json.revision`（缺省 0）；
  - `expected_revision` 非空且不等于当前值 → 409（`plan revision mismatch:
    expected X, current Y`）；
  - 新 `plan_json` 基于原 dict 更新 `tasks/reasoning/complexity`，并写
    `revision = current + 1`；**保留未知字段**（verification/team 等）——修复
    现有实现整盘重建导致 `verification` 丢失的问题；
  - 响应增加 `revision`。
- 前端：`orchRunClient.updatePlan(..., expectedRevision?)` 透传；`PlanCard`
  新增可选 `planRevision` prop，`handleStart` 调用时传；`PlanApprovalBar` 从
  `taskBoard.planRevision` 传入。
- 测试：无 expected 兼容旧调用且 revision 自增；mismatch 409；verification 保留；
  前端 client 载荷包含 expected_revision。

### A2 事件订阅统一（SSE/NDJSON）

- `orchEventStream.ts` 新增：
  - `subscribeOrchEventsSSE(options)`：fetch
    `GET /api/v1/orchestration/runs/{id}/events?after_seq=`，按 SSE 帧解析
    （`id:`/`event:`/`data:`，空行分帧），逐条 yield `RunEvent`；支持 AbortSignal。
  - `subscribeRunEvents(options)`：Electron（`window.electronAPI.listen`）→ 既有
    IPC NDJSON；否则优先 SSE，**在未产出任何事件前**失败则回退既有 direct NDJSON
    路径（避免重复/丢事件）。
- `useOrchEventSubscription` 与 `Orchestration.tsx` 改用 `subscribeRunEvents`。
- 测试：SSE 帧解析（单帧/多帧/分块）；非 Electron 走 SSE URL；SSE 失败回退
  NDJSON；Electron 分支仍走 IPC。

## 4. 实施步骤

- [x] **M1（D1）** 通用工具卡运行态 + 测试。
- [x] **M2（D2）** 委派 fan-out 聚合 + 测试。
- [x] **M3（A1）** 计划修订 CAS（后端 + 前端 expectedRevision + 测试）。
- [x] **M4（A2）** 事件订阅统一（SSE + 回退 + 接线 + 测试）。
- [x] **M5 收口** 定向/全量测试、typecheck/lint/ruff/py38/架构棘轮、提交、推送、PR；合并后 win7 cherry-pick。

## 5. 风险与依赖

- CAS 只加可选字段，旧客户端/测试不受影响；REST 更新仅允许派发前，与
  dispatcher 运行期写入不并发。
- 保留未知 plan_json 字段属于修复性变更，需确认既有修订测试对键序的精确断言
  （`json.dumps` 字典键序）。
- SSE 鉴权复用 `getWebAuthHeaders`；桌面端不切换传输（避免双通道重复消费）。
- D1/D2 纯展示，不动事件与 store 形状；字体只用既有 token。
- 本轮无新迁移、无依赖变更。

## 6. 验收标准

1. 运行中工具卡有 spinner，成功后转对勾、失败转红叉。
2. 子代理实时面板按 agent 聚合计数并显示每组最新步骤，明细可展开。
3. 计划修订支持 expected_revision：过期修订返回 409；成功写入 revision 自增且
   保留 verification 等未知字段；前端开始执行时携带当前 revision。
4. 桌面端仍走 IPC NDJSON；Web/远程走 SSE；SSE 不可用时回退 NDJSON。
5. 全量测试与 CI 绿。
