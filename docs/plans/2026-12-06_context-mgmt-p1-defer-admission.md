# 上下文管理 P1 批次：defer-to-real-usage + 最终准入阶梯（2026-12-06）

## 背景与目标

P0 收口（PR #3556/#3558）已合并。按二轮调研路线，P1-11 的"BPE/CJK 估算"前提已基本满足
（`token_estimator` 已有中文 0.7 tok/字校准与可选 tiktoken），真正缺口在压缩触发决策与
压缩后准入。本批次落地两项：

1. **P1-9 defer-to-real-usage**：只有本地估算、且软超限（估算 ≤ min(预算 × 1.25,
   window − max(max_tokens, BUFFER_TOKENS))）时，先发一轮真实请求等 provider 实报，
   避免估算误差触发的无谓机械压缩（破坏 prompt cache）；越过物理封顶或硬超限时
   仍立即压缩。
2. **P1-8-lite 最终准入阶梯**：迭代边界的机械压缩（microcompact/first_aid）后仍
   超预算 5% 以上时，调用 `compact_for_overflow`（激进工具剪枝 + 最旧消息 shadow）
   作为最后一级；机械层 + 准入合并为**一条** `compaction_events`
   （kind=mechanical, trigger=turn_threshold）；仍超限才计入熔断失败计数。

参考：hermes `should_defer_preflight_to_real_usage`；minimax H-ladder + final admission；
deepseek「每轮重测、准入失败不授权重试」；openclaw 预判路由。

## 涉及文件

- `backend/core/legacy/agent.py` — `_compact_if_over_budget`：延后判定 + 最终准入 +
  晋升事件记录；新增常量 `_DEFER_SOFT_OVERAGE_RATIO`
- `backend/tests/unit/test_agent_run_loop.py` — 新增 4 个用例（软超限延后、硬超限压缩、
  provider 实报触发压缩、最终准入 shadow）
- `docs/technical/185-context-management-optimization.md` — 新增 P1 批次小节
- `architecture-baseline.json` — agent.py 行数基线按实际更新

## 技术方案

### 1. Provider 证据优先与软超限延后

在 `_compact_if_over_budget` 预算判定后：

```python
has_provider_evidence = anchored is not None or provider_prompt_tokens > 0
ceiling = gate_budget * 1.25
if window > 0:
    ceiling = min(ceiling, window - max(max_tokens or 0, BUFFER_TOKENS))
if not has_provider_evidence and before <= ceiling:
    return failures   # 等一轮真实请求
```

- 有锚点/实报时行为不变（仍然压缩）。
- 无证据且硬超限时行为不变（立即压缩，避免超大请求）。
- 延后只影响"估算略超"场景；若 provider 随后拒绝，走既有 overflow recovery。

### 2. 最终准入阶梯

pipeline 机械压缩后若 `after > gate_budget × 1.05`：

1. 调 `compact_for_overflow(messages, max(1, gate_budget))`；
2. 若 `final_tokens` 有下降：就地替换 messages，更新 report
   （`layers_applied += "final_admission"`、`layer_savings`、`final_tokens`）；
3. `prepare(record_event=False)` + `pipeline.record_report(report)` 在准入后
   **一次性**记账（kind=mechanical，trigger=turn_threshold）；
4. 仍 `after > gate_budget` 才 `failures + 1`（熔断计数语义不变）。

这样避免"带着超预算请求直接发给 provider → 400 → 事后恢复"的一整轮浪费；
5% 容差内的轻微超限不触发删除（估算误差范围）。

## 实施步骤

- [x] 步骤 1：创建 worktree `feat/context-mgmt-p1-defer-admission`
- [x] 步骤 2：agent.py 实现延后判定 + 准入阶梯 + 遥测
- [x] 步骤 3：新增 5 个单测（含 `SAGE_COMPACT_FINAL_ADMISSION` 开关）并更新既有用例
- [x] 步骤 4：更新技术文档 §185 与棘轮基线（agent.py 4625 / test_agent_run_loop.py 1390）
- [x] 步骤 5：定向测试 77 passed + ruff + py38 扫描 0 违规 + 架构检查通过
- [x] 步骤 6a：code review 两轮（原 HIGH/MEDIUM 全部修复）→ 待 commit/push/PR
- [ ] 步骤 6b：CI 全绿
- [ ] 步骤 7：合并后 cherry-pick 到 release/win7

## 风险

| 风险 | 缓解 |
|---|---|
| 延后可能导致 oversized 请求 | 软阈值受 `window − max(max_tokens, BUFFER)` 物理封顶；硬超限立即压缩；provider 拒绝走 overflow recovery |
| 最终准入删旧消息影响连续性 | 仅超预算 5% 以上才触发；保留续接说明；沿用既有 `compact_for_overflow` 配对安全切点；`SAGE_COMPACT_FINAL_ADMISSION=0` 可关闭 |
| agent.py 棘轮增长 | 实施后按实际行数更新 baseline（只改该条目） |
