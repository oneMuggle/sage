# 写作与审稿的确定性证据检索接地（批次 3）

> 执行者注意：按任务顺序逐项执行，完成后把对应步骤勾选为 `[x]`。
> 本计划是「科研流水线与智能体能力整合」的批次 3 首选切片：先把写作/审稿从
> 「全量摘要截断注入」升级为「按相关性选证据片段」；完整工具循环（多轮 LLM +
> 检索工具）留作后续批次，见文末。

## 背景与目标

当前写作与审稿的接地方式：

- `research_writing/prompts.py:build_section_writing_messages` 把每篇白名单文献
  的摘要**截断到 400 字全量注入**，claims 只取前 15 条（不做相关性选择）；
- `peer_review/reviewers.py:run_reviewer` 只收到论文正文，护照文献池仅用于
  **事后** cite key 确定性绑定，不进入提示词；
- 项目已有护照语料（`papers.jsonl` 含标题/摘要/作者，`claims.jsonl` 含
  claim_id/section/text/citation_keys/verdict）与 `passport_paper_keys` 读取器。

目标（可独立验收）：

1. 新增纯函数模块 `backend/literature/grounding.py`：把 papers 摘要切句、
   把 claims 切成证据单元，按查询文本的词面相关度**确定性**排序，在
   字符预算内选出 top-k 片段；
2. 分节写作改用「白名单卡片（key+标题）+ 相关证据片段」，替换全量摘要截断；
3. 模拟审稿把同一证据摘录注入每位审稿人的提示词（仍保持互盲：只是共享语料，
   不共享彼此输出）；
4. 不引入嵌入/网络依赖，保持评测与测试的确定性（py38 兼容）。

## 涉及的文件与模块

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/literature/grounding.py` | 新增 | 句子切分 / 查询分词 / 证据单元 / 选片 / 渲染（纯函数） |
| `backend/tests/unit/test_literature_grounding.py` | 新增 | 打分、预算、确定性、CJK/ASCII 分词测试 |
| `backend/research_writing/prompts.py` | 修改 | 分节写作改用 grounding 块；白名单卡片保留 |
| `backend/tests/research_writing/test_prompts_grounding.py` | 新增 | 提示词包含相关片段、不含无关摘要、白名单完整 |
| `backend/research_pipeline/artifacts.py` | 修改 | 新增 `passport_corpus(store, project_id)` → (papers, claims) |
| `backend/peer_review/reviewers.py` | 修改 | `run_reviewer/run_panel` 接受 `evidence_digest`，注入模板 |
| `backend/peer_review/router.py` | 修改 | `ground_with_passport` 时装载语料并构建摘录 |
| `backend/tests/unit/test_research_pipeline/test_peer_review_evidence.py` | 新增 | 提示词含摘录；路由装载语料；空语料降级 |
| `docs/plans/2026-12-09_research-writing-grounding.md` | 本文件 | 实施中勾选 |
<<<<<<< HEAD
| `docs/technical/209-literature-grounding-pack.md` | 完成后新增 | 技术章节（win7 同步时按独立编号顺延） |
| `docs/technical/README.md` | 完成后追加索引行 | win7 编号 209（独立序列） |
=======
| `docs/technical/205-literature-grounding-pack.md` | 完成后新增 | 技术章节（win7 同步时按独立编号顺延） |
| `docs/technical/README.md` | 完成后追加索引行 | main 编号 205（合并时确认） |
>>>>>>> origin/main

## 技术方案

### 确定性打分与选片

- **查询分词**：中文按二元组（单字片段保留单字），ASCII 按 `[A-Za-z0-9_]+`
  且长度 ≥ 2 的小写词元；
- **打分**：`hits / sqrt(unit_token_count)`，`hits` 为查询词元在单元中出现的
  个数（去重）；避免长文本靠篇幅占优；
- **排序**：`(-score, kind 优先级, paper_key, verdict, text)`，kind 优先级
  `claim=0 < abstract=1`，保证同分稳定；
- **claims 保障**：claims 与 abstracts 分开排名。claims 取 top `max_claim_units`
  条（零相关时按 verdict=supported 优先、其后按 key/文本稳定序兜底；且
  `max_claim_units` 会被夹紧到不超过 `max_units`），再与 abstract 单元
  按总预算 `max_units` / `max_chars` 合并——已核验 claim 不因词面不重合被全部丢弃；
- **预算**：单元文本按 `snippet_chars` 截断（换行/连续空白折叠为单空格）；超预算
  单元跳过，不回退挤占；输出以 `<<EVIDENCE>>…<<END_EVIDENCE>>` 包裹，调用方
  须声明该块为外部参考资料而非指令；

### 分节写作提示词

保留「白名单 key + 标题卡片」段（保证模型知道全部可引用 key）；删除每篇摘要的
400 字全量渲染，改为 `## 证据片段（按本章节相关性检索）` 块：claim 行渲染
`[claim:<verdict>] 文本（引用键：k1, k2）`，摘要行渲染 `[paper_key] 片段`。
查询文本 = `plan.title + plan.summary`。

### 审稿证据摘录

- `run_reviewer(role, paper_content, llm_call, paper_keys=None, timeout=None,
  evidence_digest="")`：模板尾部新增「文献证据摘录」段，空摘录渲染为「（未提供）」；
- `run_panel(..., evidence_digest="")` 原样透传，保持并发互盲；
- 路由在 `ground_with_passport=True` 时用 `passport_corpus` 装载 papers+claims，
  以 `paper_content` 前 2000 字为查询构建摘录；
- `passport_corpus` 复用 `passport_paper_keys` 的目录解析（zip 去后缀；路径来自
  内部产物表），claims.jsonl 缺失时返回空列表（fail-open，与现有接地一致）。

## 实施步骤

### 任务 1：`backend/literature/grounding.py` 纯函数（TDD）

**文件：**
- 新增：`backend/literature/grounding.py`
- 测试：`backend/tests/unit/test_literature_grounding.py`

**接口（后续任务依赖）：**
- `EvidenceUnit(kind, text, paper_key=None, citation_keys=(), verdict=None, score=0.0)`
- `split_sentences(text) -> List[str]`
- `query_terms(text) -> Set[str]`
- `build_units(papers, claims, *, snippet_chars=200) -> List[EvidenceUnit]`
- `select_units(units, query, *, max_units=8, max_chars=1200) -> List[EvidenceUnit]`
- `render_units(units) -> str`
- `build_grounding_block(query, papers, claims, *, max_units=8, max_chars=1200, snippet_chars=200, max_claim_units=3) -> str`
- `build_review_digest(query, papers, claims, *, max_units=10, max_chars=1500) -> str`（任务 3 使用）

- [x] **步骤 1：先写失败测试**

```python
# backend/tests/unit/test_literature_grounding.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""grounding 纯函数测试：分词 / 打分 / 预算 / 确定性 / 渲染。"""
from __future__ import annotations

from backend.literature.grounding import (
    EvidenceUnit,
    build_grounding_block,
    build_units,
    query_terms,
    render_units,
    select_units,
    split_sentences,
)


def _paper(key: str, abstract: str, title: str = "") -> dict:
    return {"paper_key": key, "title": title or key, "abstract": abstract}


def test_split_sentences_handles_cjk_and_ascii() -> None:
    parts = split_sentences("第一句。第二句！Third one. Fourth?  ")
    assert parts == ["第一句。", "第二句！", "Third one.", "Fourth?"]


def test_query_terms_uses_cjk_bigrams_and_ascii_words() -> None:
    terms = query_terms("检索增强 RAG retrieval")
    assert "检索" in terms
    assert "索增" in terms
    assert "rag" in terms
    assert "retrieval" in terms
    assert "r" not in terms  # ASCII 单词至少 2 字符


def test_relevant_abstract_ranks_first() -> None:
    papers = [
        _paper("pa", "本文研究蛋白质折叠的分子动力学。"),
        _paper("pb", "检索增强生成通过外部知识提升事实一致性。"),
    ]
    units = build_units(papers, ())
    selected = select_units(units, "检索增强生成的事实一致性", max_units=2)
    assert selected[0].paper_key == "pb"


def test_budget_limits_units_and_chars() -> None:
    papers = [_paper(f"p{i}", "检索增强生成的事实一致性研究。" * 20) for i in range(5)]
    units = build_units(papers, (), snippet_chars=50)
    selected = select_units(units, "检索增强", max_units=3, max_chars=120)
    assert len(selected) <= 3
    assert sum(len(unit.text) for unit in selected) <= 120


def test_selection_is_deterministic_across_runs() -> None:
    papers = [_paper("pa", "甲方向。"), _paper("pb", "甲方向。")]  # 同分
    units = build_units(papers, ())
    first = [unit.paper_key for unit in select_units(units, "甲方向", max_units=2)]
    second = [unit.paper_key for unit in select_units(units, "甲方向", max_units=2)]
    assert first == second == ["pa", "pb"]


def test_claims_are_guaranteed_even_without_overlap() -> None:
    claims = [
        {"text": "完全无关的主张甲。", "verdict": "supported", "citation_keys": ["p1"]},
        {"text": "无关的主张乙。", "verdict": "unverified", "citation_keys": []},
    ]
    papers = [_paper("p1", "检索增强生成的背景介绍。")]
    block = build_grounding_block("检索增强", papers, claims, max_claim_units=1)
    assert "完全无关的主张甲" in block  # 零相关但 supported 优先保留 1 条


def test_render_units_formats_claim_and_abstract() -> None:
    units = [
        EvidenceUnit(kind="claim", text="甲", citation_keys=("k1", "k2"), verdict="supported"),
        EvidenceUnit(kind="abstract", text="乙", paper_key="p9"),
    ]
    rendered = render_units(units)
    assert "[claim:supported] 甲（引用键：k1、k2）" in rendered
    assert "[p9] 乙" in rendered


def test_empty_inputs_return_empty_block() -> None:
    assert build_grounding_block("查询", (), ()) == ""
```

- [x] **步骤 2：跑测试确认失败**

```bash
cd /home/fz/project/sage/.worktrees/feat-research-writing-grounding
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_grounding.py -q
```

预期：`ModuleNotFoundError: backend.literature.grounding`。

- [x] **步骤 3：实现**

```python
# backend/literature/grounding.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""写作 / 审稿共享的确定性证据检索（grounding）。

把文献护照的 papers（标题/摘要）与 claims（核验账本）切成证据单元，
按与查询文本的词面相关度做确定性排序，在预算内选出 top-k 片段，
供分节写作与模拟审稿做提示词接地。纯函数、无 IO、无嵌入依赖。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Any, Iterable, List, Optional, Sequence, Set, Tuple

_SENTENCE_END_RE = re.compile(r"(?<=[。！？!?])\s*|(?<=[.])\s+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RE = re.compile(r"[一-鿿]+")

_KIND_ORDER = {"claim": 0, "abstract": 1}
_VERDICT_ORDER = {"supported": 0, "unverified": 1}


@dataclass(frozen=True)
class EvidenceUnit:
    """一条可注入提示词的证据片段。"""

    kind: str  # "claim" | "abstract"
    text: str
    paper_key: Optional[str] = None
    citation_keys: Tuple[str, ...] = ()
    verdict: Optional[str] = None
    score: float = 0.0


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        value = obj.get(key, default)
    else:
        value = getattr(obj, key, default)
    return value if value is not None else default


def split_sentences(text: str) -> List[str]:
    raw = (text or "").strip()
    if not raw:
        return []
    return [part.strip() for part in _SENTENCE_END_RE.split(raw) if part.strip()]


def query_terms(text: str) -> Set[str]:
    """CJK 二元组 + ASCII 小写词元（≥2 字符）。"""
    terms: Set[str] = set()
    lowered = (text or "").lower()
    for word in _ASCII_WORD_RE.findall(lowered):
        if len(word) >= 2:
            terms.add(word)
    for chunk in _CJK_RE.findall(lowered):
        if len(chunk) == 1:
            terms.add(chunk)
            continue
        for index in range(len(chunk) - 1):
            terms.add(chunk[index:index + 2])
    return terms


def _score(text: str, terms: Set[str]) -> float:
    if not terms:
        return 0.0
    unit_terms = query_terms(text)
    if not unit_terms:
        return 0.0
    hits = sum(1 for term in terms if term in unit_terms)
    if not hits:
        return 0.0
    return hits / math.sqrt(len(unit_terms))


def _truncate(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _claim_unit(claim: Any, snippet_chars: int) -> Optional[EvidenceUnit]:
    text = _truncate(str(_get(claim, "text", "") or ""), snippet_chars)
    if not text:
        return None
    keys = _get(claim, "citation_keys", ()) or ()
    if isinstance(keys, str):
        keys = (keys,)
    return EvidenceUnit(
        kind="claim",
        text=text,
        citation_keys=tuple(str(key) for key in keys),
        verdict=str(_get(claim, "verdict", "") or "") or None,
    )


def _paper_units(paper: Any, snippet_chars: int) -> List[EvidenceUnit]:
    key = str(_get(paper, "paper_key", "") or "")
    return [
        EvidenceUnit(
            kind="abstract",
            text=_truncate(sentence, snippet_chars),
            paper_key=key or None,
        )
        for sentence in split_sentences(str(_get(paper, "abstract", "") or ""))
    ]


def build_units(
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    snippet_chars: int = 200,
) -> List[EvidenceUnit]:
    units: List[EvidenceUnit] = []
    for paper in papers or ():
        units.extend(_paper_units(paper, snippet_chars))
    for claim in claims or ():
        unit = _claim_unit(claim, snippet_chars)
        if unit is not None:
            units.append(unit)
    return units


def _rank(units: Sequence[EvidenceUnit], terms: Set[str]) -> List[EvidenceUnit]:
    scored = [replace(unit, score=_score(unit.text, terms)) for unit in units]
    return sorted(
        scored,
        key=lambda unit: (
            -unit.score,
            _KIND_ORDER.get(unit.kind, 9),
            unit.paper_key or "",
            unit.verdict or "",
            unit.text,
        ),
    )


def _fit_within_budget(
    units: Sequence[EvidenceUnit],
    *,
    max_units: int,
    max_chars: int,
    used_units: int = 0,
    used_chars: int = 0,
) -> List[EvidenceUnit]:
    selected: List[EvidenceUnit] = []
    for unit in units:
        if used_units + len(selected) >= max_units:
            break
        if used_chars + len(unit.text) > max_chars:
            continue
        selected.append(unit)
        used_chars += len(unit.text)
    return selected


def select_units(
    units: Sequence[EvidenceUnit],
    query: str,
    *,
    max_units: int = 8,
    max_chars: int = 1200,
) -> List[EvidenceUnit]:
    """按查询相关度排序后做预算内选片；全零分时按原文顺序兜底。"""
    ranked = _rank(units, query_terms(query))
    positive = [unit for unit in ranked if unit.score > 0]
    fallback = [unit for unit in ranked if unit.score <= 0]
    selected = _fit_within_budget(positive, max_units=max_units, max_chars=max_chars)
    if not selected:
        selected = _fit_within_budget(
            fallback, max_units=max_units, max_chars=max_chars
        )
    return selected


def render_units(units: Sequence[EvidenceUnit]) -> str:
    lines: List[str] = []
    for unit in units:
        if unit.kind == "claim":
            keys = "、".join(unit.citation_keys) or "无"
            lines.append(
                f"- [claim:{unit.verdict or 'unverified'}] {unit.text}（引用键：{keys}）"
            )
        else:
            prefix = f"[{unit.paper_key}] " if unit.paper_key else ""
            lines.append(f"- {prefix}{unit.text}")
    return "\n".join(lines)


def build_grounding_block(
    query: str,
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    max_units: int = 8,
    max_chars: int = 1200,
    snippet_chars: int = 200,
    max_claim_units: int = 3,
) -> str:
    """构建提示词用接地块：claims 保障性入选 + abstracts 相关性补足。"""
    terms = query_terms(query)
    claims_ranked = sorted(
        _rank(build_units((), claims, snippet_chars=snippet_chars), terms),
        key=lambda unit: (
            -unit.score,
            _VERDICT_ORDER.get(unit.verdict or "", 9),
            unit.text,
        ),
    )
    selected_claims = _fit_within_budget(
        claims_ranked[: max(max_claim_units, 0)],
        max_units=max_claim_units,
        max_chars=max_chars,
    )
    used_chars = sum(len(unit.text) for unit in selected_claims)
    used_units = len(selected_claims)

    paper_ranked = _rank(build_units(papers, (), snippet_chars=snippet_chars), terms)
    positive = [unit for unit in paper_ranked if unit.score > 0]
    selected_papers = _fit_within_budget(
        positive or paper_ranked,
        max_units=max_units,
        max_chars=max_chars,
        used_units=used_units,
        used_chars=used_chars,
    )
    return render_units(selected_claims + selected_papers)


def build_review_digest(
    query: str,
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    max_units: int = 10,
    max_chars: int = 1500,
) -> str:
    """审稿用证据摘录（比写作更宽预算，claims 最多 4 条）。"""
    return build_grounding_block(
        query,
        papers,
        claims,
        max_units=max_units,
        max_chars=max_chars,
        max_claim_units=4,
    )
```

- [x] **步骤 4：跑测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_grounding.py -q
```

- [x] **步骤 5：提交**

```bash
git add backend/literature/grounding.py backend/tests/unit/test_literature_grounding.py
git commit -m "feat(grounding): 文献证据确定性检索选片（写作/审稿共用）"
```

### 任务 2：分节写作接入 grounding

**文件：**
- 修改：`backend/research_writing/prompts.py`（`build_section_writing_messages`）
- 测试：`backend/tests/research_writing/test_prompts_grounding.py`

- [x] **步骤 1：先写失败测试**

```python
# backend/tests/research_writing/test_prompts_grounding.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""分节写作提示词：白名单卡片 + 相关性证据片段。"""
from __future__ import annotations

from types import SimpleNamespace

from backend.research_writing.prompts import build_section_writing_messages


def _brief():
    return SimpleNamespace(
        research_question="检索增强生成如何提升事实一致性？",
        hypotheses=("RAG 能降低幻觉率",),
        key_concepts=("检索增强", "事实一致性"),
    )


def _paper(key: str, title: str, abstract: str):
    return SimpleNamespace(
        paper_key=key, title=title, year="2024", venue="ACL", abstract=abstract
    )


def _plan(keys):
    return SimpleNamespace(
        id="s1", title="相关工作", summary="检索增强生成综述", source_keys=tuple(keys)
    )


def test_whitelist_keys_all_rendered():
    papers = [
        _paper("p1", "RAG 综述", "检索增强生成的系统综述。"),
        _paper("p2", "其他", "蛋白质折叠。"),
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1", "p2"]), papers=papers
    )[1]["content"]
    assert "[p1]" in user and "[p2]" in user


def test_relevant_snippet_replaces_full_abstract_dump():
    long_abstract = "检索增强生成通过外部知识提升事实一致性。" * 30  # >400 字
    papers = [_paper("p1", "RAG", long_abstract)]
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), papers=papers
    )[1]["content"]
    assert "证据片段（按本章节相关性检索）" in user
    assert long_abstract not in user
    assert "检索增强" in user


def test_irrelevant_paper_abstract_not_dumped():
    papers = [
        _paper("p1", "RAG", "检索增强生成的事实一致性。"),
        _paper("p2", "Bio", "蛋白质折叠的分子动力学模拟。" * 40),
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1", "p2"]), papers=papers
    )[1]["content"]
    assert "蛋白质折叠的分子动力学模拟。蛋白质" not in user


def test_claims_rendered_with_verdict():
    papers = [_paper("p1", "RAG", "检索增强生成。")]
    claims = [
        {"text": "RAG 降低幻觉率。", "verdict": "supported", "citation_keys": ["p1"]}
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), papers=papers, claims=claims
    )[1]["content"]
    assert "[claim:supported]" in user
    assert "RAG 降低幻觉率" in user
```

- [x] **步骤 2：跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/research_writing/test_prompts_grounding.py -q
```

- [x] **步骤 3：实现**

`backend/research_writing/prompts.py`：
- 顶部 import：`from backend.literature.grounding import build_grounding_block`；
- `build_section_writing_messages` 的文献段落改为「卡片 + grounding 块」，删除摘要与
  `_format_claims` 段（`_format_claims` 保留给大纲提示词）：

```python
    user += "\n## 可引用文献（paper_key 白名单）\n"
    allowed = list(plan.source_keys)
    if not allowed:
        user += "（本节无强制引用要求，禁止引入白名单外引用）\n"
    paper_map = {paper.paper_key: paper for paper in papers}
    for key in allowed:
        paper = paper_map.get(key)
        if paper is None:
            continue
        year = paper.year or "?"
        venue = paper.venue or ""
        user += f"- [{key}] {paper.title} ({year}) {venue}\n"

    grounding = build_grounding_block(
        query=f"{plan.title}\n{plan.summary or ''}",
        papers=[paper_map[key] for key in allowed if key in paper_map],
        claims=claims or (),
    )
    if grounding:
        user += "\n## 证据片段（按本章节相关性检索）\n"
        user += grounding + "\n"
```

- [x] **步骤 4：跑测试 + 既有写作测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/research_writing/test_prompts_grounding.py \
  backend/tests/research_writing/test_section_writer.py \
  backend/tests/research_writing/test_outline.py -q
```

- [x] **步骤 5：提交**

```bash
git add backend/research_writing/prompts.py backend/tests/research_writing/test_prompts_grounding.py
git commit -m "feat(writing): 分节写作改为相关性证据片段接地"
```

### 任务 3：审稿注入证据摘录

**文件：**
- 修改：`backend/research_pipeline/artifacts.py`（新增 `passport_corpus`）
- 修改：`backend/peer_review/reviewers.py`（`evidence_digest` 参数 + 模板）
- 修改：`backend/peer_review/router.py`（装载语料构建摘录）
- 测试：`backend/tests/unit/test_research_pipeline/test_peer_review_evidence.py`

- [x] **步骤 1：先写失败测试**

```python
# backend/tests/unit/test_research_pipeline/test_peer_review_evidence.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""审稿证据摘录：提示词注入 + 路由装载护照语料。"""
from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.peer_review.models import ReviewerRole
from backend.peer_review.reviewers import run_reviewer
from backend.peer_review.router import create_peer_review_router
from backend.research_pipeline.artifacts import MemoryArtifactStore, passport_corpus


def _make_llm(captured):
    async def llm(prompt: str) -> str:
        captured.append(prompt)
        return "SUMMARY: ok\n[MINOR] 小问题 | 详情 | 建议 | 位置 | 证据\n"

    return llm


def test_run_reviewer_injects_digest():
    captured = []
    digest = "- [claim:supported] RAG 降低幻觉率（引用键：p1）\n- [p1] 检索增强生成综述。"
    asyncio.run(
        run_reviewer(
            ReviewerRole.DOMAIN,
            "论文内容：我们在三个数据集上评估。",
            _make_llm(captured),
            evidence_digest=digest,
        )
    )
    assert digest in captured[0]
    assert "文献证据摘录" in captured[0]


def test_run_reviewer_without_digest_renders_placeholder():
    captured = []
    asyncio.run(run_reviewer(ReviewerRole.METHODOLOGY, "正文", _make_llm(captured)))
    assert "（未提供）" in captured[0]


def test_passport_corpus_reads_papers_and_claims(tmp_path):
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    (run_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1", "title": "T", "abstract": "摘要。"}) + "\n",
        encoding="utf-8",
    )
    (run_dir / "claims.jsonl").write_text(
        json.dumps({"text": "主张。", "verdict": "supported"}) + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )
    papers, claims = asyncio.run(passport_corpus(store, "proj-1"))
    assert papers and papers[0]["paper_key"] == "p1"
    assert claims and claims[0]["verdict"] == "supported"


def test_router_digest_reaches_llm(tmp_path):
    captured = []
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    (run_dir / "papers.jsonl").write_text(
        json.dumps(
            {"paper_key": "p1", "title": "RAG 综述", "abstract": "检索增强生成。"}
        )
        + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )
    app = FastAPI()
    app.include_router(
        create_peer_review_router(
            llm_provider=lambda: _make_llm(captured), artifact_store=store
        )
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/peer-review/run",
        json={
            "project_id": "proj-1",
            "paper_title": "T",
            "paper_content": "检索增强生成的评估。",
        },
    )
    assert resp.status_code == 200
    assert any(
        "文献证据摘录" in prompt and "RAG 综述" in prompt for prompt in captured
    )
```

- [x] **步骤 2：跑测试确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline/test_peer_review_evidence.py -q
```

- [x] **步骤 3：实现**

`artifacts.py`：抽出护照目录解析（`_passport_dir`），新增：

```python
async def passport_corpus(
    store: ArtifactStore, project_id: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """读取最新护照的 (papers, claims) 行；缺失/损坏时返回空列表（fail-open）。"""
    dir_path = await _passport_dir(store, project_id)  # 与 passport_paper_keys 共用
    if dir_path is None:
        return [], []
    try:
        papers = [row for row in read_jsonl(Path(dir_path) / "papers.jsonl") if isinstance(row, dict)]
    except (OSError, ValueError) as exc:
        logger.warning("读取护照文献池失败: %s", exc)
        return [], []
    claims_path = Path(dir_path) / "claims.jsonl"
    claims: List[Dict[str, Any]] = []
    if claims_path.is_file():
        try:
            claims = [row for row in read_jsonl(claims_path) if isinstance(row, dict)]
        except (OSError, ValueError) as exc:
            logger.warning("读取护照 claims 失败: %s", exc)
    return papers, claims
```

`reviewers.py`：
- 三个 `REVIEWER_PROMPTS` 模板尾部统一改为：

```python
        "...\n\n"
        "文献证据摘录（来自文献护照，供核对事实；引用键必须来自白名单 [cite:key]）：\n"
        "{evidence_digest}\n\n"
        "论文内容：\n{paper_content}"
```

- `run_reviewer(..., evidence_digest: str = "")`：
  `prompt = template.format(paper_content=paper_content, evidence_digest=evidence_digest or "（未提供）")`
- `run_panel(..., evidence_digest: str = "")` 透传。

`router.py`：
- import `passport_corpus` 与 `build_review_digest`；
- `ground_with_passport=True` 时：

```python
        evidence_digest = ""
        if body.ground_with_passport:
            papers, claims = await passport_corpus(_artifact_store(), body.project_id)
            evidence_digest = build_review_digest(
                query=body.paper_content[:2000], papers=papers, claims=claims
            )
        reports = await run_panel(
            paper_content=body.paper_content,
            llm_call=llm,
            paper_keys=paper_keys,
            evidence_digest=evidence_digest,
            per_reviewer_timeout=...,  # 保持现有参数
        )
```

- [x] **步骤 4：跑测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_research_pipeline/test_peer_review_evidence.py \
  backend/tests/unit/test_research_pipeline/test_peer_review.py \
  backend/tests/unit/test_research_pipeline/test_peer_review_grounding_router.py \
  backend/tests/unit/test_research_pipeline/test_router.py -q
```

- [x] **步骤 5：提交**

```bash
git add backend/research_pipeline/artifacts.py backend/literature/grounding.py \
  backend/peer_review/reviewers.py backend/peer_review/router.py \
  backend/tests/unit/test_research_pipeline/test_peer_review_evidence.py
git commit -m "feat(peer-review): 审稿提示词注入护照证据摘录（互盲共享语料）"
```

### 任务 4：技术文档与计划收尾

<<<<<<< HEAD
- [x] **步骤 1：新增 `docs/technical/209-literature-grounding-pack.md`**
=======
- [x] **步骤 1：新增 `docs/technical/205-literature-grounding-pack.md`**
>>>>>>> origin/main

内容：背景（400 字全量摘要 → 相关性选片）、打分/排序/预算规则、写作与审稿两处接线、
fail-open 与确定性边界、未做事项（嵌入检索/工具循环）。

<<<<<<< HEAD
- [x] **步骤 2：`docs/technical/README.md` 追加 209 索引行**（win7 独立章号）
=======
- [x] **步骤 2：`docs/technical/README.md` 追加 205 索引行**（合并前确认 main 最大章号）
>>>>>>> origin/main

- [x] **步骤 3：勾选本计划全部步骤**

- [x] **步骤 4：提交**

```bash
<<<<<<< HEAD
git add docs/technical/209-literature-grounding-pack.md docs/technical/README.md \
=======
git add docs/technical/205-literature-grounding-pack.md docs/technical/README.md \
>>>>>>> origin/main
  docs/plans/2026-12-09_research-writing-grounding.md
git commit -m "docs(technical): 文献证据接地选片（写作/审稿）"
```

## 后续事项（本计划不实施）

- 嵌入检索接地：复用 `wiki` 向量库与 `knowledge_retriever`，以护照全文（需先补
  PDF→文本抽取）为索引，替换词面打分；
- 完整工具循环：写作/审稿改为多轮 LLM + `literature_pipeline`/`web_search` 等
  只读工具，需要异步 agent run 装配与超时/成本护栏；
- 评测基准第 8 类：**已补**（`grounding_selection`，6 例；见
  `docs/plans/2026-12-09-grounding-benchmark-class8.md`）。

## 风险评估与依赖

| 风险 | 影响 | 缓解 |
|---|---|---|
| 词面打分对语义近邻不敏感 | 选片可能错过同义文献 | claims 保障 + 白名单卡片全量保留；嵌入检索留作后续 |
| 提示词结构变化影响既有评测/测试 | 回归 | 任务 2 步骤 4 跑既有写作测试；大纲提示词不动 |
| 审稿提示词变长 | 单次成本上升 | 摘录预算 1500 字符、claims ≤4 条 |
| 护照语料缺失/损坏 | 审稿接地缺失 | `passport_corpus` fail-open 返回空；摘录渲染「（未提供）」 |
| win7 同步 | 编号与基线差异 | 合并 main 后 cherry-pick，按 win7 独立章号（预计 209）与 baseline 补账 |

## 依赖

- 既有：`literature/pipeline_models.PaperRecord`（paper_key/title/abstract）、
  `claims.jsonl`（text/verdict/citation_keys）、`research_pipeline/artifacts` 护照解析。
- 无新增第三方依赖；py38 兼容（typing 注解 + noqa）。
