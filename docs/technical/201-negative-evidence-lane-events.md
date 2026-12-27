# 负证据二态与 lane 域事件接线

> 2026-12-07。reviewer 断言从「通过 / 不通过」二值扩展为「已确认 / 未检查 / 未通过」三态语义，
> 编排执行器的 lane 生命周期事件经 canonical 事件信封落入独立 `lane.*` 事件域。

## 1. 背景

此前 reviewer 输出只有 FACT / HYPOTHESIS / NEGATIVE_EVIDENCE 三类断言，
`compute_verdict` 把「未检查 / 无法核实」与「检查过且确认不通过」混为一谈：

- 模型没查到的范围被迫写成 `NEGATIVE_EVIDENCE` → 用户看到「断言未通过」，
  但实际从未检查过——是**假失败**；
- 或者干脆不写 → 全部断言看起来通过 → **假 PASS**。

批次 4 引入第四种断言 `UNKNOWN_NOT_CHECKED`，把「没查」显式化：

| 断言类型 | 含义 | 参与裁决 |
| --- | --- | --- |
| `FACT` | 有据可查的事实 | others 区 |
| `HYPOTHESIS` | 推测 | others 区 |
| `NEGATIVE_EVIDENCE`（confidence ≥ 0.7） | **已检查范围内确认不通过** | failed 区——唯一能判 FAIL |
| `NEGATIVE_EVIDENCE`（confidence < 0.7） | 低把握的疑似问题 | others 区 |
| `UNKNOWN_NOT_CHECKED` | 未检查 / 无法核实 | not_checked 区 |

阈值常量：`backend/orchestration/review.py::NEGATIVE_EVIDENCE_FAIL_THRESHOLD = 0.7`。

## 2. 后端裁决语义

### 2.1 分区：`partition_assertions`

返回冻结 dataclass `AssertionPartition(failed, not_checked, others)`，
兼容 `Assertion` 对象与 `to_dict()` 后的裸 dict（`_assertion_type_value` / `_assertion_confidence`）。

### 2.2 task 级：保持二值 fail-safe

`compute_verdict`（task 级）**不产出 PARTIAL**，失败方向保守：

- 空断言 → `fail`（没有可解析断言 = 未能验证）；
- 存在 failed → `fail`；
- 只有 `not_checked`（且无其它断言）→ `fail`（只有「没查」不能算通过）；
- 混合 FACT + UNKNOWN → `pass`。

### 2.3 计划级：三态 `build_plan_verification`

由 `plan_updated` 事件的 `verification` 字段下发，优先级：

| 条件（自上而下首个命中） | status | reason |
| --- | --- | --- |
| 高置信 NEGATIVE_EVIDENCE 数 > 0 | `FAIL` | `assertions_failed` |
| UNKNOWN_NOT_CHECKED 数 > 0 | `PARTIAL` | `not_checked` |
| verdict=pass 且有断言 | `PASS` | `passed` |
| verdict=fail 且有断言 | `FAIL` | `assertions_failed` |
| 其余（无断言） | `PARTIAL` | `no_assertions` |

返回键新增 `not_checked_count`（未检查条数），`evidence` 最多 3 条并按判定语境重排
（FAIL 先失败项、not_checked 先未检查项）；evidence 提取同时兼容 `Assertion` 对象
与裸 dict。

### 2.4 reviewer 提示词与复核回显

- `backend/orchestration/task_review.py::_OUTPUT_FORMAT` 增加 `[UNKNOWN_NOT_CHECKED]`
  行，并注明「NEGATIVE_EVIDENCE 仅用于已检查范围内确认不通过」；
- `backend/agents/profiles.py` reviewer 系统提示同步四型断言格式；
- `parse_review_verdict` 返回 `not_checked_count`；兜底 reason（`_derive_reason`）与
  `partition_assertions` 同口径：**低置信负证据不抢占 reason**；
- `build_review_block` 回显文案随三态分支：真负证据「请修复」、仅未检查「请补查」、
  无断言「请补充断言」、pass 但含未检查「部分通过」。

## 3. 前端展示

- `PlanVerificationPayload` 增加 `not_checked_count?: number`；
- `src/widgets/chat/verificationNarrative.ts::normalizeVerification`：
  缺 `reason` 的版本偏斜记录按 `failed_count > not_checked_count > verdict` 兜底
  （与新记录显式 reason 一致的优先级；未检查绝不误报失败）；
- 文案：`${n} 项未检查，结论不完整` / `存在未检查项，结论不完整`（缺计数时中性措辞）。

## 4. lane 域事件接线

### 4.1 事件类型

`backend/domain/orch_events.py::LaneEventType`（独立于 `task.*` 域，避免同一生命周期
在 task 域重复出现并制造幽灵任务实体）：

| LaneEvent | canonical event_type |
| --- | --- |
| READY | `lane.ready` |
| RUNNING | `lane.running` |
| RUNNING + provenance=RETRY | `lane.retrying` |
| SUCCEEDED | `lane.succeeded` |
| FAILED | `lane.failed` |
| STOPPED | `lane.stopped` |
| 其他（进度等） | `lane.progress`（兜底） |

### 4.2 适配与接线

`backend/orchestration/run_event_adapter.py`：

- `_LANE_EVENT_TYPES` 显式映射 + retrying 特例 + `_FALLBACK_EVENT_TYPE = lane.progress`；
- `canonical_task_id(lane)`：`lane.metadata["task_id"]` 优先，回退 `lane.task_id`
  （lane 空间 task id 为 `task-t1`，task 空间为 `t1`）；
- `CallbackRunEventSink` / `build_run_event_sink(None) → None`；
- 执行器在 `run_event_sink is None or not run_id` 时 no-op（adapter seq=0，
  EventHub 在锁内重排单调 seq）。

### 4.3 前端消费

- `orchEventStream.ts` 的 `EVENT_TYPES` allowlist 收录 7 种 `lane.*`（否则 Ipc/NDJSON 解析丢弃）；
- `orchEvents.ts` 增加 `RunEventType` 联合成员与 `isLaneEvent` 守卫；
- `runControlStore.applyEventToSnapshot` 对 `lane.*` 短路：仍推进 `last_event_seq` /
  记录 `eventsByRunId`，但**不投影成任务**（防幽灵任务）；`laneBoardStore` 安全忽略未知类型；
- `EventTimeline` 增加 7 种文案（「Lane 就绪 / 执行中 / 重试中 / 完成 / 失败 / 停止 / 进展」），
  lane 图标 `◇`，颜色复用 `succeeded/failed/retrying` 子串匹配。

## 5. 测试与门禁

- 后端：`test_review_module.py`（三分区 / 三态映射 / 回显文案 / Assertion 对象 evidence）、
  `test_task_review.py`（not_checked_count、低置信负证据不抢占 reason）、
  `test_run_event_adapter.py`（7 型映射 + retrying 特例 + canonical_task_id）、
  `test_executor_canonical_publish.py`（lane.ready→running→succeeded）、`test_reviewer_role.py`；
- 前端：`orchEventStream.test.ts`（7 种 lane.* 全量放行）、`runControlStore.test.ts`
  （lane 事件不造幽灵任务）、`RunSummaryPanel.test.tsx`（PARTIAL/not_checked 渲染）、
  `verificationNarrative.test.ts`（缺 reason 兜底优先级、文案不出现「未通过」）。
