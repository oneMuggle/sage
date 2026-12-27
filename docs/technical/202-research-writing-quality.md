# 文献与写作质量纪律（P2-4）

> 2026-12-07 新增。写作阶段此前只有**结构性**引用核验（P0-4 的
> `verify_section_citations`：未知 key + min_sources 硬门禁），正文的
> **措辞与证据纪律**没有任何刻度——铺垫开场（"值得注意的是…"）、空泛夸大词
> （"comprehensive"）、元话语（"本节将讨论…"）、强断言无引用
> （"所有模型都会…"）都只能靠人眼发现。
>
> 本里程碑把调研原文（`/home/fz/project/academic` 对标 academic-paper 的
> `references/writing_quality_check.md` 与 citation-check 引用纪律）落到 sage：
> **纯函数确定性写作质量检查**，advisory-only（只提示、不阻塞、不改写）。
> 计划：`docs/plans/2026-12-07_research-writing-quality.md`。

## 一、纯函数检查器（`backend/research_writing/quality_check.py`）

与 §200 `quality_gate.py` 同一风格：**不调 LLM、无状态、可单测**。
复用 `section_writer.CITATION_RE`（`[cite:key]`）与 `count_words`。

| kind | 触发 | 说明 |
|---|---|---|
| `throat_clearing` | 铺垫开场词组 | EN 11 组（`it is important to note that` / `it should be noted that` / `when it comes to` …，大小写不敏感）+ ZH 5 组（`值得注意的是` / `需要指出的是` / `众所周知` / `毋庸置疑` / `不言而喻`）；逐句一条 |
| `vague_term` | 空泛夸大词 | EN 词表（`delve` / `comprehensive` / `robust` / `pivotal` / `paradigm` …）按词边界匹配，**`paradigm shift` 豁免**；ZH 4 词（`深入探讨` / `全面提升` / `极大地` / `至关重要`）；同词**聚合为一条**，snippet 为「term」出现 N 次 |
| `meta_commentary` | 元话语 | `本节将(讨论\|介绍\|阐述\|分析\|聚焦)` / `this section (will\|discusses\|examines)` / `this paper will discuss` / `we now turn to`（IGNORECASE） |
| `uncited_strong_claim` | 强断言无引用 | 仅 `requires_citations=True` 的章节启用：句内含强断言词（EN `all` / `always` / `never` / `undoubtedly` / `proves that`…；ZH `所有` / `总是` / `从未` / `显然` / `证明了` / `必然`…）且**不含** `[cite:` |
| `material_gap` | 材料缺口占位符 | 段落内出现 `[MATERIAL GAP]` / `[MATERIAL GAP: 说明]`（anti-leakage 协议，见 §193 §十；按段落扫描，说明内可含句末标点）；提示补材料后替换为正文或删除该要点 |

数据结构（frozen dataclass，py38 兼容写法）：

```python
@dataclass(frozen=True)
class WritingQualityIssue:
    kind: str; severity: str; paragraph: int; snippet: str; suggestion: str

@dataclass(frozen=True)
class WritingQualityReport:
    issues: Tuple[WritingQualityIssue, ...]
    counts: Dict[str, int]      # 按 kind 聚合
    citation_count: int         # [cite:…] 出现次数
    word_count: int
    clean: bool                 # issues 为空——仅表示"无提示"，不参与任何门禁
```

`check_writing_quality(text, requires_citations=False, max_issues_per_kind=10)`：

- 段落按 `\n\s*\n` 切分，句子按 `。！？!?` 与「`.` + 空白」切分，
  按文档顺序逐句扫描，issue 携带 0-based 段落序号；
- 每 kind 最多 `max_issues_per_kind` 条（保持顺序截断），防止长文刷屏；
- `severity` 恒为 `advisory`；**任何输入都不会产生"阻塞"语义**。

## 二、DTO 读时派生（`backend/research_writing/router.py`）

`SectionStateDTO` 新增 `quality: Optional[dict] = None`。
**不落库、不改 store schema、不新增端点、不新增 IPC**——`quality` 由
`_section_to_dto(state, template_section)` 在读时从章节正文 + 模板节 flags 纯函数派生：

- `state.content` 为空 → `quality = None`（未生成的章节不提示）；
- `requires_citations` 与引用核验共用 `_resolve_citation_requirements`
  （模板节缺失时从严为 `True`），保证「引用核验未通过」与「质量提示」口径一致；
- `_session_to_dto` 用 `session.template_id` 经缓存的 `get_template()` 解析，
  模板缺失（`ValueError`）→ 记 warning 日志、质量提示照常输出，**不抛错**。

generate / save / confirm 三个端点的响应均携带 `quality`。

## 三、前端（`src/features/research-workspace`）

- `researchWritingApi.ts`：新增 `WritingQualityIssueView` / `WritingQualityView`，
  `WritingSectionStateView.quality: WritingQualityView | null`。
- `WritingWorkspace.tsx` 章节卡片：引用核验徽标旁增加「写作质量提示（N）」
  折叠按钮（`text-warning`，`aria-expanded`）；展开后逐条渲染
  「中文 kind 标签：snippet — suggestion」（`border-warning/30` 提示底色）。
  `issues` 为空时不渲染按钮。
- **纯提示**：不影响「确认本节」等任何按钮的可用性；硬门禁仍是
  confirm 时的引用核验（`ok=False` → HTTP 422）。

## 四、评测基准第 7 类（`backend/research_pipeline/benchmark.py`）

延续 §199 的回归棘轮：`GATE_KINDS` 追加 `"writing_quality"`（现 7 类），
`_EVALUATORS` 新增 `_eval_writing_quality`（调纯函数，返回
`{"kinds": 去重排序, "clean": bool}`），`_check_expected` 对 `kinds`（与
sorted 后比较，JSON 顺序不敏感）和 `clean` 断言。

`benchmark_cases.json` 新增 6 例：

| 用例 | 断言 |
|---|---|
| `clean_text_no_hints` | 双引用干净文本 → `kinds=[]`、`clean=true` |
| `throat_clearing_flagged` | EN+ZH 铺垫开场 → `[throat_clearing]` |
| `vague_terms_aggregated` | 多句重复空泛词 → 单条 `[vague_term]` |
| `meta_commentary_flagged` | "本节将讨论…" → `[meta_commentary]` |
| `uncited_strong_claim_flagged` | `requires_citations=true` + "所有模型…" → `[uncited_strong_claim]` |
| `cited_strong_claim_not_flagged` | 强断言带 `[cite:…]` → `[]`、`clean=true` |

CLI `python -m backend.research_pipeline.benchmark` 现覆盖 30 例、7 类门禁，
全部 accuracy=1.00，任何失败 exit 1。探针测试
`test_probe_writing_quality` 直测底层函数，防 fixture 与实现脱节。

## 五、边界与约束

- **advisory-only 是纪律不是建议**：ARS 原文要求"non-blocking prompts for
  judgment, not vocabulary bans, punctuation quotas or a pass/fail score"——
  `clean` 永不用于门禁判定、不阻塞确认、不改写正文。
- 误报容忍：词表为启发式，命中不代表错误；显式豁免（如 `paradigm shift`）
  与逐 kind 上限控制噪音。
- **py38 兼容**：`backend/research_writing/` 在 release/win7 共享，
  新代码一律 `typing.Tuple/Dict/Optional`，无 PEP 585/604；
  win7 的 `scripts/check_py38_compat.py` 与 `backend/tools/py38_hazard_scan.py`
  双守卫本地已验证 0 违规。
- 性能：纯字符串扫描，单节 <1ms；读时派生，无持久化成本。

## 六、对标优化 P1：规则库扩充（2026-12-21）

> 对标 nature-polishing style-guardrails / ARS writing quality check / consistency sweep（M2 批次，全部 advisory）

- **overclaim**（`KIND_OVERCLAIM`）：proves / proved / proven / conclusively /
  unprecedented / superior / revolutionary / irrefutable + 中文 无可辩驳 / 前所未有 /
  史无前例 / 彻底证明 / 完全颠覆——附安全替换建议。
- **AI-slop 词表扩充**（并入 `vague_term`）：compelling / meticulous / seamless /
  navigate / landscape / illuminate / unveil / transformative / innovative。
- **em_dash**（`KIND_EM_DASH`）：「—」出现超过 `EM_DASH_THRESHOLD=3` 次提示
  （Nature 系期刊默认避免破折号）。
- **consistency**（`KIND_CONSISTENCY`）：同一数值多种写法（如 92% 与 92.0%）+
  连字符/空格术语变体（如 state-of-the-art 与 state of the art 混用）。

## 七、对标优化 M3：写作侧补强（2026-12-21）

- **草稿多版本留痕**（P2-5，迁移 v53 `writing_draft_versions`）：
  `WritingSessionRepository.update_session` 草稿内容变化（且非空）自动快照
  （每会话 version 递增、`char_count`、`created_at`）；端点见
  `backend/research_writing/draft_router.py`——
  `GET /sessions/{id}/draft-versions`（列表无正文）、
  `GET /sessions/{id}/draft-versions/{version}`（全文）、
  `POST .../draft-versions/{version}/restore`（恢复 = 写回 draft 并自动记为新版本，
  旧版本永不被覆盖）。
- **演示实测 QA**（P2-4 ②，`presentation_qa.py`）：`inspect_pptx_bytes` 读回
  `.pptx` 按「字号 × 框宽估算行数 → 估算高/框高 = fullRatio」五档
  （OVERFLOW>1.10 / SPILLAGE 1.00–1.10 / FULL 0.90–1.00 / SPARSE 0.70–0.90 /
  EMPTY<0.70，与 Reel/paper2poster 同阈值）；`POST /sessions/{id}/presentation`
  响应增 `qa` 字段（advisory，估算非渲染实测）。
- **citation F1**（P2-2 ②，`citation_metrics.py`）：`citation_f1(cited, gold,
  p0)` → precision/recall/F1 + `missing_p0` + `p0_recall`（gold=节
  `source_keys`，P0 必引漏引单列）；`agentic_eval` 写作用例结果增
  `citation_f1` 字段（不改 `ok` 语义）。
- **Skill 分层**（P2-6）：`paper-writing` / `cnki-research` / `academic-search`
  大块正文移入 `references/`（按需指针 + 资源索引自动收录），SKILL.md 瘦身
  并设行数上限守卫（`test_shipped_skill_layering.py`）。
