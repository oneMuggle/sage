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
  `【用户迟到回答 · 问题 {id}】问题：…\n回答：选项：A；补充：…`；空答返回空串；
  总长超过 `MAX_LATE_ANSWER_CHARS`（4000）截断（含「…（已截断）」标记在内
  总长 ≤ 4000）。

### 2.2 闸口（`backend/services/question_gate.py`）

- `QuestionRequest` 新字段 `timed` / `timeout_secs` / `expires_at`
  （`expires_at = created_at + timeout_secs`）；`to_dict()` **仅 timed 时**
  附带 `timed`/`timeout_secs`/`expires_at`/`late_expires_at`
  （`late_expires_at = expires_at + LATE_ANSWER_TTL_S`；旧契约逐字不变）。
- `UserQuestionGate.request(req, timeout, late_handler=None)`：timed 超时返回
  `answered_by="timed_out"`（旧路径仍 `"timeout"`）；提供 `late_handler` 时在
  **超时同一同步块内**登记迟到表（与超时判定原子化，消除「超时到登记之间
  answer 落空」的竞态窗口）。
- **迟到回答登记**：`_LateEntry(req, expires_at, handler)` + `LateAnswerHandler`
  类型别名；`register_late(req, handler, ttl=LATE_ANSWER_TTL_S=300)`；
  `late_pending()`（TTL 内可答题目）；迟到表带容量上限
  `MAX_LATE_ENTRIES=64`（超限淘汰最早过期条目），并在登记/`answer`/`pending`
  入口清理过期条目。`answer(request_id, answers, custom)` 在 pending 未命中时
  pop late 表 → 过期返回 False、否则构造
  `QuestionAnswer(..., answered_by="late")` 调用 `handler(req, answer)`
  （返回是否接受；异常按未接受 False）；单次消费 —— 但**非空答案 + handler
  瞬时失败**时放回条目保留重试窗口（空答案拒绝则消费）。`clear()` 同时清 late 表。
- `question_routes`：`GET /questions/pending` 并入 `late_pending()`（断线重连
  补拉仍可答的定时题目）；`POST /questions/{id}/answer` 增回答载荷上限校验
  （`MAX_ANSWERS_PER_QUESTION=32` / `MAX_ANSWER_ITEM_CHARS=8192` /
  `MAX_CUSTOM_ANSWER_CHARS=8192`，超限返回 `{"ok": false, "error":
  "answer_too_large"}` 不触达 gate）。

### 2.3 agent 接线（`backend/core/legacy/agent.py`）

- ask_user_question 分支：`resolve_timed_timeout(args)` → `QuestionRequest.create(...,
  timed=…, timeout_secs=…)`；emit 事件（timed 字段随 `to_dict`）。
- `_await_question_answer(req, session_id)`：timed 请求按 `req.timeout_secs`
  等待（否则沿用 `question_timeout`/默认 300）；经签名探测把
  `late_handler=…` 透传 `gate.request`（原子登记）；窄签名 gate 桩（无
  `late_handler` kwarg）回退到超时后补调 `gate.register_late`。
- `_make_late_answer_handler` 送达语义（**写前账本 + steering 投递**）：
  1. 非空答案一律**先写** `agent_deliveries` 账本（`handle_id=f"late-answer-{request_id}"`,
     `kind="late_answer"`, `description=question[:120]`, `content=text`；
     已有记录按 `(session_id, handle_id, kind)` 经 `get_by_handle` 复用
     `delivery_id`，幂等不重复）；
  2. 本 run 仍在运行（注入窗口打开）→ `inject_user_message(text,
     delivery_id=…)`：下一迭代边界以 user 消息进入上下文，drain 真正进入
     本轮上下文时经 `_delivery_ack` 批量回执 `mark_delivered`；若 run 在同一
     边界收尾清空了未 drain 的 steering，账本记录仍 pending → 下次轮次由
     `deliver_pending_agent_notes` 补达（at-least-once，不丢答案）；
  3. 注入窗口关闭 → 账本记录成功即返回 True（下次轮次补达）；
  4. 空答 / 无 session 且注入失败 → False（路由返回 `unknown_or_expired`）。
- 仅 timed_out 路径向工具注入 `timed_out=True`（旧阻塞路径调用形状逐字不变，
  窄签名测试桩兼容）。
- `_consecutive_unanswered`：`gui` 应答清零、`timeout` 累加；**`timed_out`
  既不累加也不清零**（「到期先继续」是正常路径，不占连续未应答配额）。

### 2.4 补达文案（`backend/api/chat_stream_support.py`）

`_format_delivery_note` 增 `late_answer` 分支：直接返回迟到回答正文（不套
「后台子代理失败·补达」前缀）。

### 2.5 前端

- `UserQuestion` 类型增可选 `timed`/`timeout_secs`/`expires_at`/`late_expires_at`
  （`src/shared/api/types/chatAndEventTypes.ts`）。
- `QuestionDialog`：timed 题目显示倒计时（`剩余 mm:ss`，500ms 时钟推进；剩余
  秒数与过期判定由当前时钟同步推导 —— 首帧/切换提问不出现虚假 0:00 或陈旧帧）；
  到 0 后保留对话框并显示「已超时，Agent 已继续执行；仍可提交答案，将作为
  后续补充消息送达。」（`question-timed-out-banner`），提交仍走
  `questions_answer` → 后端 late 分支，成功后 toast「已作为补充消息送达」
  （`question.timed.late_sent`）；过期后 Escape 仅关闭对话框（不再提交空答案）。
- **流结束保留迟到窗口**：`useQuestionState.resolveOnStreamEnd(sid)` 替换流
  结束/重连清理处的 `resolve(sid)` —— 仅当 timed 提问**等待已到期**
  （`expires_at` 已过，后端超时分支已原子登记 late handler）且仍在迟到窗口内
  （`late_expires_at` 之前，缺省 `expires_at + 300s`）才保留对话框继续可补答；
  未到期即流结束（run 被取消/出错，后端未登记 late）随流结束清除。迟到窗口
  过期后对话框自动关闭（`resolveRequest(request_id)` 按 id 精确关闭，不动
  其它会话的待答提问）；提交结束/过期 Escape 同样按 id 关闭。
- i18n zh/en 补 `question.timed.remaining` / `question.timed.expired` /
  `question.timed.late_sent`。

## 3. 契约与常量

| 名称 | 值 |
|---|---|
| `DEFAULT_TIMED_ASK_TIMEOUT_S` | 120 |
| `MIN_TIMED_ASK_TIMEOUT_S` / `MAX_TIMED_ASK_TIMEOUT_S` | 5 / 600 |
| `LATE_ANSWER_TTL_S` | 300（秒） |
| `MAX_LATE_ENTRIES` | 64 |
| `MAX_LATE_ANSWER_CHARS` | 4000 |
| `MAX_ANSWERS_PER_QUESTION` | 32 |
| `MAX_ANSWER_ITEM_CHARS` / `MAX_CUSTOM_ANSWER_CHARS` | 8192 / 8192 |
| `QuestionAnswer.answered_by` | 新值 `timed_out` / `late` |
| `agent_deliveries.kind` | 新值 `late_answer`（复用 v43 表，无迁移） |
| `UserQuestion` 新增键 | `timed` / `timeout_secs` / `expires_at` / `late_expires_at` |

## 4. 测试

- `backend/tests/unit/test_timed_ask.py`：参数校验/`resolve_timed_timeout`/
  `render_answer_result`/`execute(timed_out)`/`format_late_answer_message`；
  `QuestionRequest.to_dict` 条件键（含 `late_expires_at`）；gate `timed_out`
  超时（legacy 仍 timeout）/原子 `late_handler` 登记（超时即登记、gui 应答不
  登记）/late 登记/handler 调用/单次消费/TTL 过期/拒绝/异常/`clear`/容量上限
  （`MAX_LATE_ENTRIES`）/非空答案失败重试保留；agent 定时超时选择、late
  handler 写前账本 + steering drain 回执 delivered、run 收尾清空未 drain
  steering → 账本 pending → 下轮 `deliver_pending_agent_notes` 补达、幂等重投、
  ledger 回退（`agent_deliveries` + 补达文案）、空答/无 session 拒绝、timed_out
  不计连续未应答；run_loop 端到端（定时事件 payload → pending 软结果 →
  登记 handler → run 结束后 gate.answer 落账本）。
- `backend/tests/unit/api/test_question_routes.py`：载荷超限
  `answer_too_large`（条数/单项/custom）。
- 前端 `QuestionDialog.test.tsx`：倒计时/过期 banner 仍可提交/过期 Escape
  仅关闭/非定时无倒计时/fake-timer 倒计时递减 + 到零切换 banner + 卸载清定时器/
  迟到提交成功 toast/迟到窗口过期自动关闭/流结束窗口内保留对话框；
  `questionState.test.ts`：`resolveOnStreamEnd` 保留-清除-跨会话隔离 +
  `isKeptForLateAnswer` 回退。

## 5. 风险与后续

- 不传 `timed` 时全链路行为与旧版逐字一致（schema 可选字段 / to_dict 条件键 /
  工具调用形状 / 渲染默认参数）。
- 迟到回答仅 TTL 300s 内接受；过期或已被消费后 `questions_answer` 返回
  `unknown_or_expired`（前端 toast 提示并关闭）。
- 迟到回答**先写账本再投递**（at-least-once）：run 活跃时以 user steering 消息
  进入上下文并在 drain 时回执 delivered；run 已结束/收尾清空未 drain 时账本保持
  pending，下次会话轮次经 `inject_system_note` 补达。
- 后续：批次 D 其余项（泳道图等）。
