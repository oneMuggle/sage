# 科研流水线 P2-4：文献与写作质量纪律

> 2026-12-07 · feat/research-writing-quality
> 前序：P0-1 §190、P0-2 §191、P0-3 §192、P0-4 §193、P1-1 §194、P1-2 §195、
> P1-3 §197、P2-1 §198、P2-2 §199（评测基准）、P2-3 §200（可证伪性门禁）
> 调研来源：`/home/fz/project/academic` 对标调研 **原编号 P2-3**
> （academic-paper 的 `references/writing_quality_check.md` 写作质量检查 +
> citation-check 引用纪律；nature-polishing / nature-writing 的措辞纪律；
> 文献侧「声称必须有文献支撑」的引用纪律）。

---

## 背景与目标

调研结论：sage 的写作阶段目前只有**结构性**引用核验（P0-4 的
`verify_section_citations`：未知 key + min_sources），缺少**措辞与证据纪律**：

1. **写作质量无刻度**：铺垫开场（"值得注意的是…" / "It is important to note that…"）、
   空泛夸大词（"comprehensive" / "至关重要"）、元话语（"本节将讨论…"）没有任何提示。
2. **强断言无支撑检查**：正文出现"所有/总是/从未/显然/证明"等强断言且句内无
   `[cite:…]` 时，系统不提示补充证据或弱化措辞。
3. **纪律必须是 advisory**：ARS 原文明确「non-blocking prompts for judgment, not
   vocabulary bans, punctuation quotas or a pass/fail score」——不做配额、不阻塞、
   不改写正文，只把问题暴露给作者判断。

### 目标

新增**纯函数确定性写作质量检查**（不调 LLM，与 P2-3 `quality_gate.py` 同一风格）：

- **T1** `backend/research_writing/quality_check.py`：`WritingQualityIssue` /
  `WritingQualityReport` + `check_writing_quality()` 纯函数，
  覆盖 4 类问题：`throat_clearing`（铺垫开场）、`vague_term`（空泛词，聚合计数）、
  `meta_commentary`（元话语）、`uncited_strong_claim`（强断言无引用，仅
  `requires_citations=True` 的章节）。全部 `advisory`，不阻塞。
- **T2** 接线：`SectionStateDTO` 读时新增 `quality` 字段（`_section_to_dto` 纯函数派生，
  **不落库**、不改 store schema、不新增端点、不新增 IPC → 不跑 `npm run ipc:manifest`）。
- **T3** 前端：`WritingWorkspace` 章节卡片新增「写作质量提示（N）」可折叠列表
  （kind 中文标签 + 句子摘录 + 建议），纯提示、不禁用任何按钮。
- **T4** 评测基准扩容：`GATE_KINDS` 第 7 类 `"writing_quality"`（延续 P2-2 的回归棘轮）。
<<<<<<< HEAD
- **T5** 文档：`docs/technical/206-research-writing-quality.md` + README 索引行。
=======
- **T5** 文档：`docs/technical/202-research-writing-quality.md` + README 索引行。
>>>>>>> origin/main

### 非目标

- 不做 LLM 评分 / 不做自动改写（只提示，不改正文）。
- 不做 vocabulary 配额、不设 pass/fail 分数（`clean` 仅表示"无提示"，不参与门禁）。
- 不做系统综述 screener / PRISMA 计数（sage 文献流水线不是 SR 工具；文献侧纪律
  聚焦「声称必须有引用支撑」，其余文献纪律已由 §195 证据绑定 / §198 种子核验覆盖）。
- 不改 confirm 门禁（引用核验 `ok=False` 仍阻塞，写作质量永不阻塞）。

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/research_writing/quality_check.py` | 新增：纯函数检查器（py38 兼容写法） |
| `backend/research_writing/router.py` | `SectionStateDTO.quality` + `_section_to_dto` 读时派生 |
| `backend/tests/research_writing/test_quality_check.py` | 新增：纯函数单测 |
| `backend/tests/research_writing/test_section_router.py` | 增补：DTO 携带 quality、未生成章节为 None |
| `backend/research_pipeline/benchmark.py` | `GATE_KINDS` 第 7 类 + evaluator + expected 判定 |
| `backend/research_pipeline/benchmark_cases.json` | 新增 `writing_quality` 用例（6 例） |
| `backend/tests/unit/test_research_pipeline/test_benchmark.py` | 增补：用例类别覆盖 |
| `src/shared/api/researchWritingApi.ts` | `WritingSectionStateView.quality` 类型 |
| `src/features/research-workspace/components/writing/WritingWorkspace.tsx` | 质量提示卡片 |
| `src/features/research-workspace/__tests__/WritingStage.test.tsx` | 增补：提示渲染测试 |
<<<<<<< HEAD
| `docs/technical/206-research-writing-quality.md` | 新增技术文档 |
=======
| `docs/technical/202-research-writing-quality.md` | 新增技术文档 |
>>>>>>> origin/main
| `docs/technical/README.md` | 索引行 |
| `docs/plans/2026-12-07_research-writing-quality.md` | 本计划（实施中勾选） |

---

## 技术方案

### T1 纯函数检查器（`quality_check.py`）

```python
@dataclass(frozen=True)
class WritingQualityIssue:
    kind: str          # throat_clearing | vague_term | meta_commentary | uncited_strong_claim
    severity: str      # 恒为 "advisory"
    paragraph: int     # 0-based 段落序号
    snippet: str       # 触发句摘录（≤ 80 字符）
    suggestion: str    # 修改建议（中文）

@dataclass(frozen=True)
class WritingQualityReport:
    issues: Tuple[WritingQualityIssue, ...]
    counts: Dict[str, int]   # 按 kind 聚合
    citation_count: int
    word_count: int
    clean: bool              # issues 为空

def check_writing_quality(
    text: str,
    requires_citations: bool = False,
    max_issues_per_kind: int = 10,
) -> WritingQualityReport: ...
```

判定细节（全部确定性、可单测）：

- **段落切分**：`\n\s*\n`；句切分：`。！？!?` 与「`.` + 空白」。
- `throat_clearing`：EN 词组大小写不敏感（`it is important to note that` /
  `it should be noted that` / `it is worth mentioning that` / `in the realm of` /
  `when it comes to` / `at the end of the day` / `with that being said` /
  `it goes without saying` / `in order to`）+ ZH 词组（`值得注意的是` /
  `需要指出的是` / `众所周知` / `毋庸置疑` / `不言而喻`）；命中句出一条。
- `vague_term`：EN 词表按词边界计数（delve/tapestry/pivotal/crucial/foster/
  showcase/testament/leverage/embark/underscore/multifaceted/nuanced/comprehensive/
  robust/intricate/cornerstone/synergy/holistic/streamline/cutting-edge/groundbreaking），
  **`paradigm shift` 豁免**；ZH 词表（`深入探讨` / `全面提升` / `极大地` / `至关重要`）；
  每个 term 聚合为一条（snippet 含出现次数）。
- `meta_commentary`：`本节将(讨论|介绍|阐述|分析)` / `this section (will|discusses|examines)` /
  `this paper will discuss` / `we now turn to`。
- `uncited_strong_claim`：仅 `requires_citations=True` 时启用；句子含强断言词
  （EN：`all ` / `always` / `never` / `undoubtedly` / `clearly shows` / `proves that`；
  ZH：`所有` / `总是` / `从未` / `毫无疑问` / `显然` / `证明了` / `充分证明` / `必然`）
  且不含 `[cite:` → 一条。
- 每 kind 最多 `max_issues_per_kind` 条；`severity` 恒 `advisory`；
  **任何情况下不产生"阻塞"语义**。

### T2 接线

- `SectionStateDTO` 增加 `quality: Optional[dict]`。
- `_section_to_dto(state, template_section=None)`：`state.content` 非空时调用
  `check_writing_quality(content, requires_citations=..., ...)` 并
  `report.to_dict()`；否则 `None`。
- 各调用点：generate/save/confirm 已持有 `template_section` 直接传入；
  `_session_to_dto` 用 `session.template_id` → `get_template()`（已有缓存）
  解析模板节映射，失败则退化为 `requires_citations=False`（不抛错）。

### T3 前端

- `WritingSectionStateView` 增加 `quality: WritingQualityView | null`。
- 章节卡片在引用核验徽标旁增加质量提示：
  - `quality.issues.length > 0` → “写作质量提示（N）” 折叠按钮，
    展开后逐条渲染 `[中文 kind 标签] snippet — suggestion`；
  - `issues.length === 0` → 不渲染（避免噪音）。
- 纯展示，不改变任何按钮可用性。

### T4 评测棘轮

- `GATE_KINDS` 追加 `"writing_quality"`；`_EVALUATORS` 新增 `_eval_writing_quality`：
  对 `case["text"]` + `case["requires_citations"]` 调纯函数，返回
  `{"kinds": [...], "clean": bool}`；`_check_expected` 比较 `kinds`（去重排序）与 `clean`。
- 6 个用例：干净文本 / 铺垫开场 / 空泛词 / 元话语 / 强断言无引用（requires_citations=true）/
  强断言但含引用（不触发）。

---

## 实施步骤（TDD）

- [x] T1：写失败测试 `test_quality_check.py`（各 kind 正例/反例 + 上限 + 段落索引）→ 实现 `quality_check.py` → 通过
- [x] T2：补 router 测试（DTO 携带 quality / 空章节 None / 模板节解析失败退化）→ 接线 → 通过
- [x] T3：补 `WritingStage.test.tsx`（有提示渲染折叠列表、无提示不渲染）→ 实现 UI → 通过
- [x] T4：补 benchmark 测试 + 6 用例 → 跑 `python -m backend.research_pipeline.benchmark` 全绿
<<<<<<< HEAD
- [x] T5：全量验证（ruff / 受影响 pytest / tsc / vitest 定向 / py38 守卫）→ 文档 §206 + README
=======
- [x] T5：全量验证（ruff / 受影响 pytest / tsc / vitest 定向 / py38 守卫）→ 文档 §202 + README
>>>>>>> origin/main
- [ ] T6：提交 → push → PR → CI 监控 → 用户确认合并 → cherry-pick release/win7（重编号 + py38 复验）

## 风险评估与依赖

- 误报风险：词表 advisory，不阻塞；`paradigm shift` 等显式豁免。
- 性能：纯字符串扫描，单节 <1ms；读时派生不落库。
- 兼容：`research_writing` 在 win7 存在 → 代码必须 py38 写法
  （`typing.Tuple/Dict/Optional`，无 PEP 585/604）。
- 依赖：无新增第三方依赖。
