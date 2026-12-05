# Off-Peak 优先级与加权调度 — Phase 1 批次 2e

> 分支：`feat/off-peak-priority`（worktree `.worktrees/feat-off-peak-priority`，基于 `origin/main 0e05b641a`）
> 上位方案：任务系统优化建议 Phase 1 的 Off-Peak 优先级子项。主/win7 均已到 v32，本批次使用 **v33**。

## 目标

Off-Peak 此前只有跨会话公平轮转（批次 2a），同类任务之间无优先级区分：低价值整理任务可能与用户显式高优先任务同时排队。本批次：

1. **schema v33**：`off_peak_tasks.priority INTEGER NOT NULL DEFAULT 0` + `(status, priority DESC, created_at ASC)` 索引。
2. **调度**：`claim_due` 候选按 `priority DESC, created_at ASC` 排序后再按会话轮转——高优先级会话/任务先进入轮转队列，同优先级仍公平。
3. **API**：`POST /off-peak/` 与 `POST /off-peak/submit` 增加 `priority`（`-10..10`，默认 0），响应模型透出。
4. **LLM 工具**：`enqueue_off_peak` schema/execute 支持 `priority`，越界（非整数或超范围）显式拒绝。
5. **去重**：同会话同标题 QUEUED 最新胜时同时更新 priority。
6. 域模型 `to_dict/from_dict` 与 `create_off_peak_task` 透传 priority（旧行缺列按 0）。

## 实施步骤

- [x] T1 v33 迁移 + schema 测试版本集合 33
- [x] T2 域模型 / 仓储（INSERT、claim 排序、update_queued、decode）
- [x] T3 Service `create_task(priority=0)` 透传（含去重更新）
- [x] T4 REST payload/响应 + LLM 工具 schema/校验/输出
- [x] T5 测试：默认 0、高优先级先 claim、去重更新 priority、API 越界 422、工具越界拒绝
- [x] T6 ruff / py38 compile / 架构检查

## 风险

- 优先级只影响"先后"，不绕过 idle level 门槛、每会话 QUEUED 上限与 `next_retry_at` 退避。
- 旧数据默认 0，行为与批次 2a 一致（公平轮转不变）。
- win7 迁移序列已到 v32，v33 可直接 cherry-pick；py38 已 compile 验证。
