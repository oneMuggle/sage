# 多信号 Runaway 守卫（软提醒）：result / ABAB / same-error / no-progress

> 2026-12-18 · 第五轮对标（round5）剩余 P2 建议 —— 「多信号 runaway guard」。
> 对标 minimax runaway-guard 信号（exact action repeat / ABAB / same error /
> unchanged progress / polling）与 hermes steer-first guardrail（先提醒后停）。

## 背景与目标

现状：legacy `run_loop` 的 B2 工具复读守卫（`agent.py`）只按**单一信号**判定
——「相同 (工具名, 规范化参数) 签名」累计计数（`tool_sig_counts`）：
软限 3 注入一次 system 提醒、硬限 5 拦截执行。以下失控模式会漏检：

- **结果不变但参数微变**（轮询类工具带时间戳/游标参数）：签名不同不计数；
- **ABAB 交替循环**：两个签名交替出现，每个各 2 次，不到软限 3；
- **同类错误反复**：错误相同但入参不同（换输入撞同一堵墙）；
- **连续无进展**：多步重复读取同一状态，无新结果/无改动。

目标：新增**多信号**软守卫 —— 每次迭代顶部从 step record 判定上述信号，
首次命中每类信号注入一次 system 软提醒（不硬阻断；既有 B2 软提醒/硬拦截
保持不变）；`SAGE_RUNAWAY_GUARD=0` 可整体关闭。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/core/legacy/runaway_guard.py`（新） | 纯逻辑无 IO：`RunawayConfig`（window=8 / same_error_limit=2 / unchanged_result_limit=3 / no_progress_limit=3 / env 开关 `SAGE_RUNAWAY_GUARD`）；`RunawayVerdict(signal, detail, nudge)`；`RunawayGuard.record_step(record) -> tuple[RunawayVerdict, ...]`（每类信号全 run 只返回首次）；信号 `abab_cycle`（签名序列尾 A,B,A,B 且 A≠B）/ `same_error`（窗口内相同 error digest ≥2）/ `unchanged_result`（窗口内相同非空结果 digest ≥3）/ `unchanged_progress`（连续 ≥3 步 `productive=False`） |
| `backend/core/legacy/iteration_budget.py` | `StepRecord` 增 `result_digests: Tuple[str, ...] = ()`（本步**全部**非空 tool 结果 digest，不去重 —— runaway guard 判 unchanged_result 用）；`build_step_record` 填充；既有字段语义不变 |
| `backend/core/legacy/agent.py` | `run_loop` 初始化 `_runaway_guard = RunawayGuard.from_env()`；迭代顶部 `build_step_record` 后 `record_step(step)` → 命中且新信号时 `messages.append({"role":"system","content": verdict.nudge})` + `logger.warning` |
| `docs/technical/234-runaway-guard-multi-signal.md` + README | 技术章节（main §234——原 §233 与 WebDAV MCP #3893 撞号后顺延；win7 合并时按现状顺延） |
| `architecture-baseline.json` | `agent.py` 新实值 |

## 数据与契约

- 信号名（`RunawayVerdict.signal`）：`abab_cycle` / `same_error` /
  `unchanged_result` / `unchanged_progress`。
- 阈值：`window=8`（最近 8 个工具调用/结果）、`same_error_limit=2`、
  `unchanged_result_limit=3`、`no_progress_limit=3`。
- 提醒文案中文 system 消息（每条含信号类型与简短证据，≤300 字符），
  每类信号每 run 至多一次。
- 开关：`SAGE_RUNAWAY_GUARD`（默认开；`0/false/off/no` 关闭）。
- 不改事件面/前端；不新增硬阻断（硬拦截仍只有 B2 repeat_hard）。

## 实施步骤

- [x] 步骤 1：`iteration_budget.py` 增 `StepRecord.result_digests` + `build_step_record` 填充 + 单测。
- [x] 步骤 2：新模块 `runaway_guard.py`（配置/逐信号判定/去重/nudge 文案）+ 单测
  （abab / same_error / unchanged_result / unchanged_progress / once-per-kind / 阈值边界 / env 关闭）。
- [x] 步骤 3：`agent.py` run_loop 接线 + run_loop 级集成测试（伪造 llm 响应触发
  unchanged_progress 等 nudge；确认 system 提醒进入 messages 且不破坏工具消息次序）。
- [ ] 步骤 4：文档 §234 + README + baseline 实值；全量门禁（ruff / import-linter /
  py38 / architecture）；独立 subagent code review 并按发现修复。
- [ ] 步骤 5：main PR → CI 绿 → squash merge → win7 cherry-pick（py38 适配）→
  CI 绿 → merge → 计划删除 docs PR 双分支 → 清理 → 更新记忆。

## 风险评估与依赖

- **兼容性**：不改变既有 B2 复读守卫的软/硬限行为；`StepRecord` 新字段带默认值；
  nudge 为 system 消息（与 todo/verify 收尾闸门同款，OpenAI 兼容端点允许）。
- **误伤**：软提醒不阻断执行；窗口/阈值保守（3 步/8 窗口）；被提醒后模型
  正常换路即不再触发（窗口滑动后信号消失）。
- **架构棘轮**：`agent.py` 增长（更新 baseline 实值）；新模块 <200 行。
- **py38**：`from __future__ import annotations` + `Tuple/Deque` typing 写法。
- 依赖：无新表/无迁移。
