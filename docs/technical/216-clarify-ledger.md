# 澄清决策账本 + 计划三节（已确认边界 / 关键假设 / 待定问题）

> 2026-12-15 · 第五轮对标（round5）批次 B 的"澄清决策账本"项（P2-N）。

## 1. 背景

`plan_preflight._clarify` 此前只把已答结论拼成文本列表（`问: …\n{rendered}`）：
**超时未答**只写一条泛化"按合理默认执行"提示，**用户跳过（Escape 空提交）直接
丢弃**——逐题决策（`answered` / `skipped` / `unanswered`）无结构化记录、不进
事实账本；计划格式也没有固定小节把"已确认边界 / 关键假设 / 待定问题"显式分离。

## 2. 实现

### 2.1 `backend/orchestration/clarify_ledger.py`（新）

- `ClarifyEntry(question, status, answer="", header=None)` ·
  `ClarifyOutcome(entries)`（实现 `__len__`/`__bool__`，兼容既有调用点）。
- `format_conclusions(entries)`：`answered` 保持既有 `问: {question}\n{rendered}`；
  `skipped` → `未答澄清（用户跳过）: …（按合理默认值执行，并在计划中写明关键假设）`
  （skip ≠ 授权）；`unanswered` → `未答澄清（超时）: …（同款提示）`。
- `to_normalized_facts(entries)`：`answered → predicate="clarified"`（置信度 1.0）、
  `skipped/unanswered → predicate="assumed"`（置信度 0.5）；subject=问题文本、
  value=回答（或固定 `未答→按合理默认值执行`），按账本 `MAX_SUBJECT_CHARS /
  MAX_VALUE_CHARS` 裁剪。
- `ingest_clarify_facts(session_id, entries)`：经 `FactLedgerRepository.record`
  入账（`scope=session_id`，受 `fact_ledger_enabled` 门控），全程 fail-open。

### 2.2 `plan_preflight` 接线

- `_clarify` 返回 `ClarifyOutcome`：逐题判 `timeout → unanswered`、
  `UNANSWERED_MARKER → skipped`、否则 `answered`（answer=rendered）。
- `run_plan_preflight`：`_split_clarify_result` 归一化（`ClarifyOutcome` 或既有
  测试桩 `List[str]`）→ `result["clarifications"]` 仍为字符串列表（下游 scout goal /
  planner context / plan_mode_preflight bullet 无需改动）；有 entries 时调用
  `ingest_clarify_facts(session_id, entries)`。

### 2.3 计划三节

`_PLAN_MODE_DIRECTIVE` 计划格式新增 `## 已确认边界`（来自需求澄清的用户明确结论）/
`## 关键假设`（未澄清项按合理默认值形成的假设）/ `## 待定问题`（仍需用户确认的点）。

## 3. 测试

- 新增 `test_clarify_ledger`：三态结论格式、outcome len/bool/conclusions、
  facts 谓词与置信度、subject 裁剪、入账门控（无 session / 开关关）与 fail-open。
- `test_plan_preflight`：Escape 跳过 → 逐题"用户跳过"结论；answered 以
  `ClarifyEntry` 形式进入入账口。
- `test_chat_plan_mode`：指令含三节标题。
- 定向回归 **62 passed**（clarify_ledger / plan_preflight ×3 / plan_mode /
  plan_mode_preflight 套件）；ruff / py38 扫描 0 违规；架构棘轮按协议更新
  （legacy_routes 3661；`plan_preflight.py` 824 行入基线）。

## 4. 风险与后续

- `clarifications` 仍为字符串列表（新增未答/跳过行），下游零改动。
- 同会话重复预检同题同答 → 账本 IDEMPOTENT；不同答 → SUPERSEDE（账本既有语义）。
- 后续（另批）：非阻塞 timed ask（答案后续注入）、Recommended 选项标注。
