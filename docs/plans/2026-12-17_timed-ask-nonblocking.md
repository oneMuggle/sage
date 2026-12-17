# 非阻塞定时提问（timed ask，P2-X）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（预研侦察 · 非阻塞 timed ask）。
> 对标 deepseek-harness `askTimed`（前台定时等待后继续、答案后续注入）/
> minimax questionnaire TTL：Sage 当前 `ask_user_question` 阻塞最长 300s，
> 超时直接丢弃问题（"用户未回答"软结果），用户来不及回答就没了。

## 背景与目标

现状：

- `ask_user_question` 在 run_loop 特判 → `UserQuestionGate.request` 阻塞
  await，默认 300s 超时；超时返回空应答，工具渲染「用户未回答，请自行决定
  合理默认值」后循环继续 —— **问题被丢弃**，用户之后再答也无人接收。
- 前端 `QuestionDialog` 无倒计时；超时后后端请求已消失，提交只得到
  `unknown_or_expired` toast。

目标（向后兼容：不传 `timed` 时行为与旧版逐字一致）：

1. **工具 schema 增定时模式**：`ask_user_question` 可选 `timed: boolean`
   （默认 false = 旧阻塞语义）+ `timeout_secs: integer 5..600`（timed 模式
   默认 120）。timed 到时用户未答 → 工具返回 pending 软结果
   （「用户暂未回答（已转入后台等待）。请继续推进不依赖该问题的工作；若用户
   稍后回答，答案将作为补充消息送达。」），agent 继续执行不阻塞。
2. **迟到回答（late answer）**：timed 超时后问题进入 `UserQuestionGate`
   迟到可答登记（TTL 300s）；用户稍后提交答案 → `gate.answer` 命中 late
   登记，经 agent 注册的 handler 送达：
   - 原 run 仍在运行（本 agent）→ `inject_user_message`（下一迭代边界以
     user 消息「【用户迟到回答 · 问题 X】…」进入上下文，落库为 steering）；
   - run 已结束/注入窗口关闭 → 写 `agent_deliveries` 账本
     （`kind="late_answer"`，下次会话轮次由 `deliver_pending_agent_notes`
     补达，P1-1 机制复用；`_format_delivery_note` 增 late_answer 分支）。
   - 同一请求迟到回答幂等（ledger 唯一键 `(session_id, handle_id, kind)`）；
     TTL 过期/未登记的 answer 仍返回 `unknown_or_expired`。
3. **前端**：`UserQuestion` 类型增 `timed`/`timeout_secs`/`expires_at`；
   `QuestionDialog` 定时提问显示倒计时（`剩余 mm:ss`），到 0 后保留对话框并
   提示「已超时，Agent 已继续执行；仍可提交，答案将作为后续补充消息送达」
   （提交仍走同一 `questions_answer` 路由 → 后端 late 分支）；过期后 Escape
   仅关闭对话框不再提交空答案。i18n zh/en 补齐。
4. **观测/兼容**：`QuestionRequest.to_dict()` 仅 timed 时附定时字段（旧契约
   逐字不变）；`GET /api/v1/questions/pending` 额外返回仍在 TTL 内的迟到可答
   题目（断线重连可补答）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/tools/ask_user_tool.py` | schema 增 `timed`/`timeout_secs`；`validate_ask_user_args` 校验；常量 `DEFAULT_TIMED_ASK_TIMEOUT_S=120`/`MIN/MAX 5..600`/`TIMED_OUT_RESULT_TEXT`；`render_answer_result(..., timed_out=False)`；`AskUserQuestionTool.execute(..., timed_out=False)`；`format_late_answer_message(req, answer)` 纯函数 |
| `backend/services/question_gate.py` | `QuestionRequest` 增 `timed`/`timeout_secs`/`expires_at`（to_dict 条件键）；`request` timed 超时 `answered_by="timed_out"`；迟到登记 `register_late(req, handler)`/`late_pending()`/TTL 过期清理（`LATE_ANSWER_TTL_S=300`）；`answer()` 兼容 late 分支（handler 返回是否接受） |
| `backend/core/legacy/agent.py` | ask_user 分支：`timed`/`timeout_secs` 建 `QuestionRequest`；`_await_question_answer` timed 超时取 `req.timeout_secs`；timed 超时后 `gate.register_late(req, self._make_late_answer_handler(req, session_id))`；`timed_out` 注入工具；`_make_late_answer_handler`（inject_user_message → ledger 回退） |
| `backend/api/chat_stream_support.py` | `_format_delivery_note` 增 `late_answer` 分支 |
| `backend/api/question_routes.py` | `GET /pending` 合并 `late_pending()`（仍在 TTL 内可补答） |
| `src/shared/api/types/chatAndEventTypes.ts` | `UserQuestion` 增可选 `timed`/`timeout_secs`/`expires_at` |
| `src/widgets/question/QuestionDialog.tsx` | 倒计时 + 超时保留对话框（banner）+ 过期拒空提交 |
| `src/shared/lib/i18n/locales/{zh,en}/settingsAndModels.ts` | `question.timed.*` 文案 |
| `docs/technical/230-timed-ask-nonblocking.md` + README | 技术章节（main §230 / win7 §233；按 sage-2f 编号协调顺延） |

## 数据与契约

- `QuestionRequest.to_dict()`：timed 时额外 `{"timed": true,
  "timeout_secs": N, "expires_at": <epoch 秒浮点>}`；未 timed 逐字不变。
- `QuestionAnswer.answered_by` 新值：`"timed_out"`（timed 到期未答）。
- 迟到回答正文：`【用户迟到回答 · 问题 {request_id}】问题：{question}\n回答：{选项/补充}`；
  空答（仅选择跳过）不生成迟到消息。
- `agent_deliveries`：`kind="late_answer"`、`handle_id=f"late-answer-{request_id}"`、
  `description=question[:120]`、`content=迟到回答正文`。
- 上限/超时：`DEFAULT_TIMED_ASK_TIMEOUT_S=120`、`MIN=5`、`MAX=600`；
  `LATE_ANSWER_TTL_S=300`。

## 实施步骤

- [x] 步骤 1：`ask_user_tool.py` schema/校验/渲染/格式化 + 单测。
- [x] 步骤 2：`question_gate.py` timed 超时与 late 登记/answer/TTL + 单测。
- [x] 步骤 3：`agent.py` 定时接线 + late handler（inject_user_message → ledger）
  + `chat_stream_support` 补达 note + 单测。
- [x] 步骤 4：`question_routes.py` pending 合并 + 前端类型/Dialog 倒计时/
  过期态/i18n + 定向测试。
- [ ] 步骤 5：全量门禁（ruff / import-linter / py38 / tsc / eslint / prettier /
  vitest 定向 / pytest 定向 / architecture ratchet）；独立 subagent code review
  并按发现修复。
- [ ] 步骤 6：双分支 PR（main + release/win7，章节号按合并时点对齐）→ CI 绿
  → squash merge → 计划删除 docs PR 双分支 → 清理 worktree/分支 → 更新记忆。

## 风险评估与依赖

- **兼容性**：不传 `timed` 完全走旧路径（schema 可选字段 / to_dict 条件键 /
  `render_answer_result` 默认参数）；`QuestionRequest` 新字段带默认值。
- **架构棘轮**：`agent.py`（5008+）/`ask_user_tool.py`/`question_gate.py`/
  `QuestionDialog.tsx` 行数变化；逻辑优先放已有小模块，需要时更新基线实值。
- **agent.py import-linter**：新 imports 仅 `tools.ask_user_tool` /
  `services.question_gate`（已在其依赖内）。
- **迟到回答竞态**：TTL 过期自动清理；answer 时 pop 后调用 handler（单次）；
  handler 注入失败（agent 结束）转 ledger 持久化；无 session_id 时返回 False
  （unknown_or_expired）。
- **py38**：全模块 `from __future__ import annotations`；无 3.9+ 语法。
- 依赖：无新表/无迁移（复用 `agent_deliveries` v43）。
