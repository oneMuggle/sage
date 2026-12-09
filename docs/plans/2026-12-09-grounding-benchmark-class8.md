# 评测基准第 8 类：证据选片（grounding_selection）

> 批次 3 的补强项。计划简要，完成后并入技术章节 §205（main）/§209（win7）。

## 背景与目标

`backend/research_pipeline/benchmark.py` 现有 7 类确定性门禁、30 例带标签样例。
批次 3 新增的 `backend/literature/grounding.py`（写作/审稿证据选片）只有单元测试，
**没有进入带标签评测基准**——计划文档将其列为「未做事项」。

目标：新增第 8 类 `grounding_selection`，用带标签样例断言：
- 相关性排序（相关摘要排在首位）；
- claims 保障（零词面重合的 supported claim 仍入选）；
- 预算（`max_units`/`max_chars` 上限、`max_claim_units` 夹紧）；
- 同分时 supported 优先。

## 涉及的文件

| 文件 | 动作 |
|---|---|
| `backend/literature/grounding.py` | 抽出公开 `select_grounding_units()`（结构化选片），`build_grounding_block` 改为调用它（行为不变） |
| `backend/research_pipeline/benchmark.py` | `GATE_KINDS` + `_eval_grounding` + `_check_expected` 分支 + docstring |
| `backend/research_pipeline/benchmark_cases.json` | 新增 6 个 `grounding_selection` 用例（共 36 例 8 类） |
| `backend/tests/unit/test_research_pipeline/test_benchmark.py` | 探针测试 + 新用例覆盖断言 |
| `backend/tests/unit/test_literature_grounding.py` | `select_grounding_units` 行为测试 |
| `docs/technical/205-literature-grounding-pack.md` | 追加「评测基准第 8 类」段 |
| `docs/plans/2026-12-09_research-writing-grounding.md` | 未做事项 → 已补 |

## 技术方案

### 结构化选片 API

```python
def select_grounding_units(
    query, papers=(), claims=(), *,
    max_units=8, max_chars=1200, snippet_chars=200, max_claim_units=3,
) -> List[EvidenceUnit]
```

把 `build_grounding_block` 现有的 claims 保障 + 摘要补足逻辑原样搬入；
`build_grounding_block` 只剩「选片 → render_units → EVIDENCE 包裹」。行为不变，
现有 grounding/prompts/reviewer 测试全部保持绿。

### benchmark 评估器

`_eval_grounding(case)` 调用 `select_grounding_units`，输出结构化 actual：

```python
{
  "paper_keys": [u.paper_key for u in units if u.kind == "abstract"],
  "claim_texts": [u.text for u in units if u.kind == "claim"],
  "claim_verdicts": [u.verdict for u in units if u.kind == "claim"],
  "unit_count": len(units),
  "chars": sum(len(u.text) for u in units),
}
```

`_check_expected` 新分支：`paper_keys` / `claim_texts` 精确比较；`unit_count`
相等；`chars_lte` 上限。用例只写关心的字段（未写的键不比较）。

### 用例（6 个）

1. `relevant_paper_first`：RAG 查询下检索类摘要排首位；
2. `zero_overlap_supported_claim_kept`：无关但 supported 的 claim 保底入选；
3. `unit_budget_caps`：`max_units=2` 时 `unit_count==2`；
4. `char_budget_caps`：`max_chars` 限制 `chars <= max_chars`；
5. `claim_budget_clamped`：`max_units=2, max_claim_units=4` → claims ≤2；
6. `supported_tie_break`：同分 claims 中 supported 在前。

## 实施步骤

- [ ] 步骤 1：`select_grounding_units` 抽取 + 单测（行为保持：现有 21 项 grounding/prompts/review 测试全绿）
- [ ] 步骤 2：benchmark 评估器/校验分支/`GATE_KINDS` + 探针测试
- [ ] 步骤 3：`benchmark_cases.json` 追加 6 例；`run_benchmark()` 全过、`gates()` 含 8 类
- [ ] 步骤 4：文档（§205 追加小节、计划收尾）
- [ ] 步骤 5：ruff / architecture / 定向测试 / PR / win7 同步

## 风险

| 风险 | 缓解 |
|---|---|
| 抽取 API 改变既有行为 | 先跑现有 grounding/prompts/reviewer 测试对拍 |
| 用例与实现耦合过紧 | 断言语义字段（paper_keys/claim_texts/预算），不比对渲染文本 |
| 用例计数断言 | 现有测试仅要求 `>=15` 与类别集合，扩类不破坏 |
