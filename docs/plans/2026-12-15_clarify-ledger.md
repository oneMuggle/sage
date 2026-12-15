# 澄清决策账本 + 计划三节（已确认边界 / 关键假设 / 待定问题）

> 2026-12-15 · 分支 `feat/orchestration-p2n-clarify-ledger` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（round5）批次 B 的"澄清决策账本"项：

- `plan_preflight._clarify` 目前只把已答结论拼成文本列表（`问: …\n{rendered}`）；
  **超时未答**只写一条泛化"按合理默认执行"提示，**用户跳过（Escape 空提交）直接丢弃**，
  逐题决策（`answered` / `skipped` / `unanswered`）没有结构化记录，也不会进入事实账本；
- 计划模式/编排计划没有固定小节把"已确认边界 / 关键假设 / 待定问题"显式分离，
  假设只散落在正文。

目标：

1. **逐题账本**：新模块 `clarify_ledger` 定义 `ClarifyEntry`（question/header/answer/
   status）与 `ClarifyOutcome`（entries 容器，兼容既有 `len`/真值语义）。
   - `answered`（用户给出选项/自定义回答）→ 结论 `问: …\n{rendered}`（与现状同形）；
   - `skipped`（Escape 空提交 → UNANSWERED_MARKER）→ 结论
     `未答澄清（用户跳过）: …（按合理默认值执行，并在计划中写明关键假设）`（skip≠授权）；
   - `unanswered`（超时）→ 结论 `未答澄清（超时）: …（按合理默认值执行，…）`。
2. **事实账本**：`ingest_clarify_facts(session_id, entries)`（fail-open、受
   `fact_ledger_enabled` 门控）——`answered` → `predicate="clarified"` 置信度 1.0；
   `skipped`/`unanswered` → `predicate="assumed"` 置信度 0.5；subject=问题文本、
   value=回答（或"未答→按合理默认值执行"）；复查时可区分已确认结论与假设。
3. **计划三节**：`_PLAN_MODE_DIRECTIVE` 的计划格式增加
   `## 已确认边界` / `## 关键假设` / `## 待定问题`（紧邻 验收标准/风险与注意）。

兼容性：既有测试 monkeypatch `_clarify` 返回 `List[str]` —— `run_plan_preflight`
对返回值做归一化（`ClarifyOutcome` 或 list 均接受）；`ClarifyOutcome` 实现
`__len__`/`__bool__`，`run_planning_stage` 的 `describe_result` 无需改动。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/clarify_ledger.py`（新） | `ClarifyEntry` / `ClarifyOutcome` / `format_conclusions` / `to_normalized_facts` / `ingest_clarify_facts`（fail-open） |
| `backend/orchestration/plan_preflight.py` | `_clarify` 产出结构化 outcome（answered/skipped/unanswered 分流）；`run_plan_preflight` 归一化 + 入账事实 |
| `backend/api/legacy_routes.py` | `_PLAN_MODE_DIRECTIVE` 计划格式追加 已确认边界/关键假设/待定问题 三节 |
| `backend/tests/unit/test_clarify_ledger.py`（新） | 结论格式（三态）/事实谓词与置信度/ingest 门控与 fail-open |
| `backend/tests/unit/test_plan_preflight.py` | 跳过与超时逐题结论、answered 入账 spy |
| `backend/tests/unit/test_chat_plan_mode.py` | 计划三节断言 |

## 实施步骤

- [x] 步骤 1：`clarify_ledger` 模块 + 单测
- [x] 步骤 2：`_clarify` 三态分流 + `run_plan_preflight` 归一化/入账 + 测试
- [x] 步骤 3：`_PLAN_MODE_DIRECTIVE` 计划三节 + 断言
- [x] 步骤 4：定向回归（62 passed）+ ruff / py38 / 架构门禁
- [ ] 步骤 5：技术章节归档（§216）；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 6：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- **兼容性**：`clarifications` 仍为字符串列表（新增未答/跳过行），下游
  （scout goal / planner context / plan_mode_preflight bullet）无需改动。
- **事实污染**：clarify 事实 subject 用问题文本（截断至 MAX_SUBJECT_CHARS），同会话
  重复预检同题同答 → 账本 IDEMPOTENT；不同答 → SUPERSEDE（账本既有语义）。
- **后续**：非阻塞 timed ask（答案后续注入）、Recommended 选项标注另批。
