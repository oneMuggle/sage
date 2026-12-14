# Plan mode 复用只读预检（preflight）+ 澄清上限统一

> 2026-12-14 · 第五轮对标（round5）批次 B 的"预研侦察"项（P2-M）。

## 1. 背景

- `run_plan_preflight`（复杂度分类 → 需求澄清 → 只读侦察）此前**只在 multi
  编排路径调用**；plan mode 强制 `single`，仅靠 `_PLAN_MODE_DIRECTIVE` 文本
  指导调研——没有预检澄清、没有结构化事实侦察、FactReconBlock 也不可见
  （`scout_facts_detail → messages.client_meta` 只在 multi 路径写入）。
- 澄清上限不一致：`_PLAN_MODE_DIRECTIVE` 硬编码"至多 2 个问题"，而系统提示
  另有动态澄清指引（`maxClarifyQuestionsInPrompt`，默认 2、可配置），编排预检
  澄清另有 `max_clarify_questions_per_round`（默认 3）。

## 2. 实现

### 2.1 预检接入（`backend/orchestration/plan_mode_preflight.py`）

`run_plan_mode_preflight(message, emit, session_id) -> (tail_text, client_meta_json)`：

- 复用 `run_plan_preflight`（scout 结构性只读：`SageAgent(bare=True)` +
  `build_readonly_tool_registry`；受既有 `plan_preflight_enabled` /
  `SAGE_ORCH_PLAN_PREFLIGHT` 开关门控）；
- 澄清结论与事实侦察文本整理为 `## 需求澄清（用户确认）` /
  `## 事实侦察（只读预研）` 两小节，追加进 `_plan_fact_tail` —— **尾部易变区**，
  头部 system 前缀逐字节稳定（不破坏 prompt cache）；
  澄清小节带确定性收尾提示（`CLARIFY_DONE_NOTE`：已澄清完成、无新歧义
  不要重复提问，避免主模型对同一歧义二次弹窗）；多行澄清结论续行缩进；
- `scout_facts_detail` → `build_client_meta_json` → 复用 multi 同一
  `scout_facts_client_meta_json`（`messages.client_meta`）通道，前端
  **FactReconBlock 可见**；
- 全程 fail-open：预检关闭/无 LLM 配置/异常 → `("", None)`，回退纯指令模式。

`legacy_routes.py` plan_mode 分支调用该函数并把 `scout_facts_client_meta_json` /
`scout_facts_client_meta_written` 的声明上移到 mode 分支之前（plan / multi 共用）。

### 2.2 澄清上限统一

`_PLAN_MODE_DIRECTIVE` 去掉硬编码"至多 2 个问题"，改为"问题数量遵循系统澄清
指引"（系统提示已由 `_build_clarify_guidance()` 动态注入可配置上限）；预检
澄清沿用 multi 同一 `max_clarify_questions_per_round` 机制。

## 3. 测试

- 新增 `test_plan_mode_preflight`：双小节 + client_meta 透传、仅侦察/仅澄清
  小节省略、None context、无 facts 的 detail 不产 meta、异常 fail-open；
  含澄清完成提示与多行 bullet 缩进断言。
- `test_chat_plan_mode`：指令不再含"至多 2 个问题"且含"系统澄清指引"。
- 新增 `test_plan_mode_preflight_wiring`（集成，真实 `/chat/stream`）：
  `plan_mode=True` 请求经预检后小节进尾部 system、头部不含侦察节、
  `scout_facts` 落终稿 assistant 行 `client_meta`。
- 定向回归 **128 passed**（12 个文件：plan_mode_preflight / chat_plan_mode /
  plan_preflight ×2 / scout_facts / orch_settings_ask_user /
  legacy_models / chat_request_policy / legacy_routes ×2 /
  skill_catalog_wiring / plan_mode_preflight_wiring）；ruff / py38 扫描
  0 违规；架构棘轮按协议更新（legacy_routes 3659）。

## 4. 风险与后续

- plan mode 请求会多出复杂度分类/澄清/侦察 LLM 调用；与 multi 同一开关体系，
  澄清仅在 LLM 判定有显著歧义时触发。
- **已知限制（多轮 plan mode）**：对话式多轮 plan mode 的每轮消息都会重新
  跑预检（措辞变化 → scout 缓存不命中；澄清判定每轮重跑；academic 路由的
  scout_deep 会新建检索 job）。低成本缓解：澄清小节已带「不要重复提问」
  提示；按会话短路预检 → 澄清决策账本（answered/skipped/unanswered）
  另批。澄清上限仍有两个开关维度：预检用 `max_clarify_questions_per_round`
  （默认 3），系统指引用 `max_clarify_questions_in_prompt`（默认 2），
  指令文本不再硬编码数字。
- 事实侦察文本在尾部以明文注入（与 multi planner 同款先例）；untrusted
  包裹（对齐 §214 `<subagent_result trust="untrusted_data">`）列为后续。
- 预检的 `orch_preflight` / `ask_user_question` 事件走 multi 同款通道
  （QuestionDialog 全局渲染；无规划时间线也不影响功能）。
- 后续（另批）：澄清决策账本（answered/skipped/unanswered）、非阻塞 timed ask。
