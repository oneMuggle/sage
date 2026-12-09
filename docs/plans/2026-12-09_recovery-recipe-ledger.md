# P1-2 失败恢复 recipe 与恢复账本

> 日期：2026-12-09
> 分支：`feat/agent-orch-round3-p1-recovery`（worktree `.worktrees/feat-agent-orch-round3-p1-recovery`）
> 来源：第三轮对标 P1 闭环第二批（记忆 `sage-agent-orch-survey-round3-2026-12-08`）。参照 claw-code `FailureScenario → RecoveryStep → max_attempts → EscalationPolicy`（区分 attempted / not-attempted / exhausted）、minimax 失败分类（provider_quota/rate_limit/safety/infra_retryable）。

## 1. 背景

`backend/orchestration/failure_recovery.py::classify_failure` 目前只做「错误文本 → failure_class + recovery_actions（前端 chips）」的静态映射：

- 不知道恢复动作**是否被自动尝试过**（retry_count 就在旁边，但没有汇入分类结果）；
- 不区分**可重试 / 不可重试**（permission 与 timeout 得到同样的"重试"建议）；
- 不知道**何时升级**（重试耗尽后该人工介入还是放弃）；
- 失败记录只进 plan_json.failure 的 error/at，没有恢复计划留痕。

参照 claw-code：每个失败场景应有 `recovery recipe`（有序步骤）、`attempts/allowed`、`state`（not_attempted / attempted / exhausted）与 `escalation`。本批次把这三件事补进纯函数与账本，不改动作文案（前端 chips 兼容）。

## 2. 目标

- `classify_failure` 输出扩展（保留现有键不变）：
  - `retriable: bool`、`escalation: "human" | "abort" | "continue"`；
  - `recovery_plan = {scenario, steps, auto_attempts_allowed, attempt_count, max_attempts, state, escalation}`；
  - `state`：`not_attempted`（无自动尝试）/ `attempted`（尝试过但未耗尽）/ `exhausted`（可重试场景尝试次数达到上限；不可重试场景尝试过即 `attempted`）。
- 新增两类失败场景：`rate_limit`（429 / overloaded → 可重试、升级策略 continue）与 `provider_quota`（quota / 余额不足 → 不可重试、升级 human）。
- 账本：`plan_json[task].failure.recovery` 随失败回写持久化（`_record_plan_failure`）；canonical `task.failed` 与 chat `task_status` payload 同步携带 `recovery_plan`。
- 前端运行摘要：失败任务行显示恢复状态徽章（未自动尝试 / 已尝试 N 次 / 重试已耗尽 + 建议人工介入）。

不做：自动执行恢复步骤（重试仍走既有 `run_lane_with_retry` 与一键重跑通路）；跨 run 恢复账本表（plan_json 已可审计）。

## 3. 技术方案

### 3.1 `backend/orchestration/failure_recovery.py`

规则表升级为带元数据的条目（保持既有顺序与匹配关键词）：

| scenario | 关键词（示例） | retriable | escalation |
| --- | --- | --- | --- |
| timeout | timeout/timed out/超时 | True | human |
| permission | permission/denied/权限/审批 | False | human |
| budget | budget/预算/token limit | False | abort |
| blocked_by_failed | blocked_by_failed | False | human |
| context_overflow | context length/overflow | True | abort |
| acceptance | acceptance/验收/verdict | True | human |
| rate_limit（新） | 429/rate limit/overloaded/too many | True | continue |
| provider_quota（新） | quota/insufficient_quota/余额 | False | human |
| unknown（兜底） | — | True | human |

`classify_failure(error, *, attempt_count=0, max_attempts=None)`：

```python
attempted = attempt_count > 0
if not retriable:
    state = "attempted" if attempted else "not_attempted"
elif max_attempts is not None and attempt_count >= max_attempts:
    state = "exhausted"
elif attempted:
    state = "attempted"
else:
    state = "not_attempted"
```

`auto_attempts_allowed` 是 recipe 的**建议值**（不可重试场景为 0），不约束实际重试环——实际重试由 `RecoveryPolicy(on_failure="retry", max_retries=...)` 驱动；账本同时记录真实 `attempt_count` 供审计。

### 3.2 调用点 `chat_dispatcher.py`

- `_emit_task_status`（chat）与 `_publish_task_lifecycle`（canonical）failed 分支：
  `classify_failure(state.error, attempt_count=state.retry_count, max_attempts=self.settings.max_retries)`。
- `_record_plan_failure`：同样计算后写入 `failure["recovery"] = plan`（账本），保留 `_persist_plan` + `run.plan.updated`；幂等键仍为 error 文本。

### 3.3 前端

- 类型：`TaskStatusEvent`（`chatAndEventTypes.ts` 与 `llmStream.ts`）新增 `recovery_plan?`。
- `RunSummaryPanel` 失败行新增恢复状态徽章（`data-testid="run-summary-recovery-state"`）：
  - `not_attempted` → 「未自动尝试」；`attempted` → 「已尝试 N/M 次」；`exhausted` → 「重试已耗尽」；
  - `escalation === "human"` 时追加「建议人工介入」。
- 既有 chips 渲染不变。

## 4. 实施步骤

- [x] failure_recovery 规则元数据 + 新场景 + `recovery_plan`（保留旧键）
- [x] dispatcher 三处调用点（chat task_status / canonical task.failed / plan_json failure 账本）
- [x] 前端类型 + RunSummaryPanel 状态徽章 + 历史回看映射（restoreRunToBoard）
- [x] 测试：分类矩阵、dispatcher payload、plan_json 账本、组件徽章、回看恢复
- [x] ruff / py38 门禁 / 架构棘轮 / tsc / 前端定向测试
- [x] 代码评审代理复审（APPROVE：0 C/H；5 MEDIUM + 5 LOW 已修复 —— 关键词收紧/max_attempts=0 边界/幂等键含 recovery/回看映射/文案一致性/类型补声明）
- [ ] main PR + release/win7 cherry-pick（无迁移，同步简单）

## 5. 风险

| 风险 | 应对 |
| --- | --- |
| 新增场景改变既有 class 结果（如 429 原归 unknown） | 仅新增匹配词；既有场景关键词与顺序不变；既有测试全保留 |
| `recovery_plan.state` 语义被误读 | 纯展示 + 账本，不驱动自动动作；文案明确「自动尝试」 |
| dispatcher 调用点拿不到 max_retries | 用 `self.settings.max_retries`；缺失回落 None（状态按 attempted/not_attempted 推导） |
| 前端旧后端无 recovery_plan | 可选字段，缺省不渲染徽章 |

## 6. 验收

- `classify_failure` 对 8 类场景 + 3 种尝试状态（0 / 部分 / 耗尽）输出正确。
- 失败任务的 chat/canonical 事件与 plan_json 均携带一致 recovery_plan。
- 运行摘要失败行显示恢复状态徽章；既有 chips/重跑入口行为不变。
- 双分支 CI 绿。
