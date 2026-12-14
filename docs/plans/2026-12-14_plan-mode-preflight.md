# Plan mode 复用只读预检（preflight）+ 澄清上限统一

> 2026-12-14 · 分支 `feat/orchestration-p2m-plan-mode-preflight` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（round5）批次 B 的"预研侦察"项：

- `run_plan_preflight`（复杂度分类 → 需求澄清 → 只读侦察）**只在 multi 编排路径调用**；
  plan mode 强制 `single`，只靠 `_PLAN_MODE_DIRECTIVE` 文本指导调研——没有预检澄清、
  没有结构化事实侦察、FactReconBlock 也不可见（`scout_facts_detail → client_meta`
  只在 multi 路径写入）。
- 澄清上限不一致：`_PLAN_MODE_DIRECTIVE` 硬编码"至多 2 个问题"，而系统提示另有
  动态澄清指引（`maxClarifyQuestionsInPrompt`，默认 2、可配置），编排预检澄清
  另有 `max_clarify_questions_per_round`（默认 3）——同一会话出现多套口径。

目标：

1. **plan mode 复用只读预检**：在 `if data.plan_mode:` 分支调用
   `run_plan_preflight`（其 scout 结构性只读：`SageAgent(bare=True)` +
   `build_readonly_tool_registry`，且受 `plan_preflight_enabled` /
   `SAGE_ORCH_PLAN_PREFLIGHT` 既有开关门控）。产出：
   - 澄清结论 + 事实侦察文本 → 追加进 `_plan_fact_tail`（尾部易变区，**保持头部
     system 前缀稳定**，不破坏 prompt cache）；
   - `scout_facts_detail` → `build_client_meta_json` → `scout_facts_client_meta_json`
     （与 multi 同一 `messages.client_meta` 通道 → 前端 **FactReconBlock 可见**）。
2. **统一澄清上限**：`_PLAN_MODE_DIRECTIVE` 去掉硬编码"至多 2 个问题"，改为
   "数量遵循系统澄清指引"（系统提示已含动态 `_build_clarify_guidance()`）；
   预检澄清沿用 multi 同一 `max_clarify_questions_per_round` 机制。
3. 全程 fail-open：预检异常/无配置/关闭开关 → 空串（行为回退到纯指令模式）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/plan_mode_preflight.py`（新） | `run_plan_mode_preflight(message, emit, session_id)` → `(tail_text, client_meta_json)`：调用 `run_plan_preflight`，整理"需求澄清/事实侦察"尾部小节与 client_meta；异常 fail-open |
| `backend/api/legacy_routes.py` | `scout_facts_client_meta_json` 声明上移到 plan_mode 分支之前；plan_mode 分支调用 `run_plan_mode_preflight` 并回填 `_plan_fact_tail` / meta；`_PLAN_MODE_DIRECTIVE` 去掉硬编码上限 |
| `backend/tests/unit/test_plan_mode_preflight.py`（新） | 双小节/单小节/无产物/异常 fail-open/detail→meta 透传 |
| `backend/tests/unit/test_chat_plan_mode.py` | 指令断言：不再硬编码"至多 2 个问题"、保留"遵循系统澄清指引"字样 |

## 实施步骤

- [x] 步骤 1：`plan_mode_preflight` 模块 + 单测
- [x] 步骤 2：`legacy_routes` plan 分支接线（meta 声明上移 + 尾部拼接）+ 指令统一
- [x] 步骤 3：定向回归（plan_mode / preflight / orch settings / legacy 路由相关）+ ruff / py38 / 架构门禁
- [ ] 步骤 4：技术章节归档；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 5：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- **额外 LLM 调用**：plan mode 请求会多出复杂度分类/澄清/侦察调用；与 multi 同一
  开关体系（`plan_preflight_enabled` 默认开，`SAGE_ORCH_PLAN_PREFLIGHT=0` 总闸），
  且澄清仅在 LLM 判定有显著歧义时触发。
- **事件通道**：预检的 `orch_preflight` / `ask_user_question` 事件沿用 multi 同款
  通道；plan mode 前端若未渲染规划时间线也不影响功能（QuestionDialog 为全局通道）。
- **后续**：澄清决策账本（answered/skipped/unanswered）、非阻塞 timed ask 另批。
