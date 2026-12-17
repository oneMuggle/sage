# 非阻塞定时提问：askTimed + 迟到回答补送（P2-X）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（预研侦察 · 非阻塞 timed ask）。
> 对标 deepseek-harness `askTimed`（前台定时等待后继续、答案后续注入）/
> minimax questionnaire TTL。

## 1. 背景

此前 `ask_user_question` 阻塞 await `UserQuestionGate`（默认 300s），超时返回
「用户未回答」软结果后**问题被丢弃**——用户之后想答也无处提交；前端
`QuestionDialog` 无倒计时，不知道还能等多久。

## 2. 实现

### 2.1 工具 schema（`backend/tools/ask_user_tool.py`）

- `ask_user_question` 新增可选参数：
  - `timed: boolean`（默认 false = 旧阻塞语义，行为逐字不变）；
  - `timeout_secs: integer`（5–600，timed 模式默认 **120**；`validate_ask_user_args`
    校验 bool/范围；`resolve_timed_timeout(args)` 解析）。
- timed 到期未答 → `render_answer_result(..., timed_out=True)` 返回
  `TIMED_OUT_RESULT_TEXT`（「用户暂未回答（已转入后台等待）。请继续推进不依赖
  该问题的工作；若用户稍后回答，答案将作为补充消息送达。」），工具结果
  success=True，agent 继续执行。
- `format_late_answer_message(request_id, question, answers, custom)` 纯函数：
  `【用户迟到回答 · 问题 {id}】问题：…\n回答：选项：A；补充：…`；空答返回空串。

### 2.2 闸口（`backend/services/question_gate.py`）

- `QuestionRequest` 新字段 `timed` / `timeout_secs` / `expires_at`
  （`expires_at = created_at + timeout_secs`）；`to_dict()` **仅 timed 时**
  附带 `timed`/`timeout_secs`/`expires_at`（旧契约逐字不变）。
- `UserQuestionGate.request`：timed 超时返回 `answered_by="timed_out"`
  （旧路径仍 `"timeout"`）。
- **迟到回答登记**：`register_late(req, handler, ttl=LATE_ANSWER_TTL_S=300)`；
  `late_pending()`（TTL 内可答题目）；`answer(request_id, answers, custom)`
  在 pending 未命中时 pop late 表 → 过期返回 False、否则构造
  `QuestionAnswer(..., answered_by="late")` 调用 `handler(req, answer)`
  （返回是否接受；异常按未接受 False）；单次消费。`clear()` 同时清 late 表。
- `question_routes.list_pending_questions`：`GET /questions/pending` 并入
  `late_pending()`（断线重连补拉仍可答的定时题目）。

### 2.3 agent 接线（`backend/core/legacy/agent.py`）

- ask_user_question 分支：`resolve_timed_timeout(args)` → `QuestionRequest.create(...,
  timed=…, timeout_secs=…)`；emit 事件（timed 字段随 `to_dict`）。
- `_await_question_answer`：timed 请求按 `req.timeout_secs` 等待（否则沿用
  `question_timeout`/默认 300）。
- `q_answer.answered_by == "timed_out"` → `gate.register_late(question_req,
  self._make_late_answer_handler(question_req, session_id))`。
- `_make_late_answer_handler` 送达优先级：
  1. 本 run 仍在运行（注入窗口打开）→ `inject_user_message(text)`（下一迭代
     边界 user 消息进入上下文，steer 落库）；
  2. run 已结束/窗口关闭 → `AgentDeliveryRepository().record(session_id,
     handle_id=f"late-answer-{request_id}", kind="late_answer", description=
     question[:120], content=text)` —— 下次会话轮次由
     `deliver_pending_agent_notes` 补达（P1-1 机制；幂等键
     `(session_id, handle_id, kind)`）；
  3. 空答 / 无 session → False（路由返回 `unknown_or_expired`）。
- 仅 timed_out 路径向工具注入 `timed_out=True`（旧阻塞路径调用形状逐字不变，
  窄签名测试桩兼容）。

### 2.4 补达文案（`backend/api/chat_stream_support.py`）

`_format_delivery_note` 增 `late_answer` 分支：直接返回迟到回答正文（不套
「后台子代理失败·补达」前缀）。

### 2.5 前端

- `UserQuestion` 类型增可选 `timed`/`timeout_secs`/`expires_at`
  （`src/shared/api/types/chatAndEventTypes.ts`）。
- `QuestionDialog`：timed 题目显示倒计时（`剩余 mm:ss`，500ms 刷新，按
  `expires_at` 与本地时钟差值）；到 0 后保留对话框并显示「已超时，Agent 已
  继续执行；仍可提交答案，将作为后续补充消息送达。」（`question-timed-out-banner`），
  提交仍走 `questions_answer` → 后端 late 分支；过期后 Escape 仅关闭对话框
  （不再提交空答案）。i18n zh/en 补 `question.timed.remaining` /
  `question.timed.expired`。

## 3. 契约与常量

| 名称 | 值 |
|---|---|
| `DEFAULT_TIMED_ASK_TIMEOUT_S` | 120 |
| `MIN_TIMED_ASK_TIMEOUT_S` / `MAX_TIMED_ASK_TIMEOUT_S` | 5 / 600 |
| `LATE_ANSWER_TTL_S` | 300（秒） |
| `QuestionAnswer.answered_by` | 新值 `timed_out` / `late` |
| `agent_deliveries.kind` | 新值 `late_answer`（复用 v43 表，无迁移） |

## 4. 测试

- `backend/tests/unit/test_timed_ask.py`（16 例）：参数校验/`resolve_timed_timeout`/
  `render_answer_result`/`execute(timed_out)`/`format_late_answer_message`；
  `QuestionRequest.to_dict` 条件键；gate `timed_out` 超时（legacy 仍 timeout）；
  late 登记/handler 调用/单次消费/TTL 过期/拒绝/异常/`clear`；agent 定时超时
  选择、late handler 注入 steer、ledger 回退（`agent_deliveries` + 补达文案）、
  空答/无 session 拒绝；run_loop 端到端（定时事件 payload → pending 软结果 →
  登记 handler → run 结束后 gate.answer 落账本）。
- 前端 `QuestionDialog.test.tsx` +4（倒计时/过期 banner 仍可提交/过期 Escape
  仅关闭/非定时无倒计时）；question 套件 76 passed；后端相关 88 passed。
- ruff / import-linter / py38 兼容扫描 / tsc / eslint / prettier / 架构棘轮
  （baseline：agent.py 5131、chatAndEventTypes.ts 1241）全过。

## 5. 风险与后续

- 不传 `timed` 时全链路行为与旧版逐字一致（schema 可选字段 / to_dict 条件键 /
  工具调用形状 / 渲染默认参数）。
- 迟到回答仅 TTL 300s 内接受；过期或已被消费后 `questions_answer` 返回
  `unknown_or_expired`（前端 toast 提示并关闭）。
- ledger 补达走 `inject_system_note`（系统提示而非 user 气泡）——仅在原 run
  已结束时发生；原 run 活跃时以 user steering 消息进入上下文。
- 后续：批次 D 剩余 泳道图、通知协调器、Impact Brief（P2-Y 已由 sage-cd 认领）。
