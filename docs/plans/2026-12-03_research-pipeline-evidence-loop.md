# 科研流水线证据闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 passport 从"文件哈希清单"升级为跨阶段证据载体，把 claim 支撑从"布尔判定"升级为"带定位符的三级分级"，并把 `research_project` 阶段机接入 `research_writing`，形成"调研 → 写作 → 回流项目"的闭环。

**Architecture:** 三条独立可交付的增量。① 新增 `backend/literature/semantics.py` 提供确定性的语义极性判定与三级支撑级别映射；`backend/literature/support.py` 消费它，把 LLM judgment 的 locator 强制性与方向判定落到 `Claim.verdict` 与结构化 `notes` 标记上；`backend/literature/rubric.py` 再消费同一映射做分级扣分。② passport schema v1→v2，manifest 增加 `literature_corpus` / `experiment_provenance` / `claim_audit_results` 三个累积区，由新增 `backend/literature/corpus.py` 构建。③ 新增 `backend/research_project/links.py` 桥接层，负责护照目录解析与会话绑定，`ResearchPhase` 插入 `WRITING`。

**Tech Stack:** Python 3.10（main 分支）/ Python 3.8（`release/win7` 同步目标）；FastAPI；SQLite（`backend/data/database.py` 的 `Database` + `_SQLITE_LOCK`）；pytest；ruff。

**Spec:** `docs/plans/2026-11-30_academic-research-optimization.md`（M1–M6 既有计划，本方案是其增量补充）+ `docs/plans/2026-12-03_research-pipeline-evidence-loop.md` §0–§2（同文件的设计说明）。

---

## Global Constraints

- **后端 Python 环境**：所有 `pytest` / `ruff` / `python` 必须用 `/home/fz/anaconda3/envs/sage-backend/bin/python`，禁止系统 `python3`（`ModuleNotFoundError: fastapi`）。
- **py38 兼容（同步 win7 时强制）**：
  - 禁止 PEP 585 内置泛型注解（`list[str]` / `dict[str]`），即使有 `from __future__ import annotations` 也被 `scripts/check_py38_compat.py` 严格版拦截（**函数局部注解同样被拦截**）；用 `List[str]` / `Dict[str, Any]` / `Tuple[...]` / `Optional[...]`。
  - 禁止 PEP 604（`X | None`），用 `Optional[X]`。
  - `isinstance(x, (list, tuple))` 需 `# noqa: UP038`。
  - `datetime.UTC` 是 py311+，用 `datetime.now(timezone.utc)` + `# noqa: UP017`。
- **分支策略**：双分支长期共存（`main` + `release/win7`，EOL 2027-12-13）。同步只能 **cherry-pick**，禁止 `git merge release/win7`、禁止 `git branch -D release/win7`、禁止 `git push origin --delete release/win7`；main 上禁止改 `backend/requirements-py38.txt`，win7 上禁止改 `backend/requirements.txt`。
- **架构棘轮**：`architecture-baseline.json` 当前**不含** `backend/literature/` 与 `backend/research_*` 条目（已实测），本次新增文件无需登记基线；若 `backend/main.py` 行数增长则需更新基线。
- **提交规范**：conventional commits（`feat(literature):` / `feat(research):` / `docs(literature):` / `fix(literature):`），每个 Task 至少一次提交。
- **测试规范**：AAA 结构，描述性测试名，断言具体行为；每个新功能先写失败测试。
- **代码规范**：优先不可变（frozen dataclass / 返回新对象），单函数 <50 行，文件 <800 行，注释只在"为什么"非显然时写。

---

## 0. 与既有计划的关系（必读）

既有计划 `docs/plans/2026-11-30_academic-research-optimization.md` 已规划 M2–M6：

| 既有里程碑 | 内容 | 状态 |
|---|---|---|
| M1 | 研究构思与选题（ResearchIdeationAgent） | ✅ 已交付（#3408/#3414/#3417） |
| M2.1 | 论文模板系统（4 个 YAML） | ✅ 已交付（#3440） |
| M2.2 | OutlineArchitect（大纲生成） | ✅ 已交付（#3440） |
| M2.3 | SectionWriter（逐节写作） | ❌ 未实施 |
| M2.4 | DraftAssembler（草稿装配） | ❌ 未实施 |
| M2.5 | 前端写作界面 | ❌ 未实施 |
| M3 | 同行评审模拟（3 视角 + Concession Threshold） | ❌ 未实施 |
| M4 | 系统综述筛选（PRISMA） | ❌ 未实施 |
| M5 | 研究产出物扩展（Poster/Video/Blog） | ❌ 未实施 |
| M6 | 协作深度观察 | ❌ 未实施 |

**本方案不重复 M2.3–M6**，而是补上既有计划**未覆盖**、且经实测确认的三个断点。

### 实测确认的断点

2026-12-03 在 `origin/main`（`d8f0bf365`）上逐文件核查，结论如下：

**断点 A — passport 只做文件清单，不做证据载体**

`backend/literature/passport.py:35` 定义 `PASSPORT_SCHEMA_VERSION = "1"`。manifest 只含
`schema_version` / `generated_at` / `run_id` / `topic` / `site_id` / `created_at` /
`counts` / `integrity` / `files`。其中 `counts` 仅是 `papers`/`evidence`/`claims`/`queries`
四个行数计数，`files` 仅是 `{path, sha256, bytes}`。

后果：护照无法回答"这条 claim 的支撑证据是哪一条""这些实验结论从哪个产物来"。
下游（写作、审稿）拿不到结构化证据，只能重新解析 jsonl。

**断点 B — L3b 只"摄入判定"，不"定位与分级"**

`backend/literature/support.py` 的 `apply_claim_support` 把 LLM 判定合并进 `Claim.verdict`，
判定值来自 `{supported, flagged, unsupported, unclear}`。但：

- 判定结果不带**定位符**（locator / 证据引用位置），`notes` 是自由文本拼接
- `backend/literature/rubric.py` 的 `_score_logic` 只把 `UNSUPPORTED`/`UNRESOLVED`
  计入 blocking 集合，`FLAGGED` 与 `UNCLEAR` **完全不扣分**，也不进 issues
- 没有"引文存在但支撑方向相反"这类语义错误的独立识别

后果：rubric 的"逻辑"维度无法对语义支撑问题真正扣分，写得好不好与说得对不对混为一谈。

**断点 C — `research_project` 与 `research_writing` 完全未接线**

`backend/research_project/models.py:19` 的 `ResearchPhase` 止于 `OUTPUT`：

```
TOPIC_SELECTION → LITERATURE_REVIEW → PLANNING → IMPLEMENTATION → OUTPUT
```

`backend/research_project/*.py` 中**没有任何** `research_writing` / `literature` /
`passport` 的 import（`grep` 确认，仅有字符串字面量 "literature_summary"）。
反过来，`backend/research_writing/` 也不 import `research_project`。

`backend/research_writing/inputs.py:105` 的 `load_passport` 需要手工传入 `passport_dir`
字符串，且路径必须落在 `<workspace_path>/.sage/` 内。

后果：文献调研产物无法自动流入写作会话；写作结果也无法回流到项目阶段机。
两个模块之间靠用户手工搬路径。

---

## 1. 目标与非目标

### 目标

1. passport 升级为**跨阶段证据载体**，承载语料、实验溯源、claim 审计三类结构化累积区
2. claim 语义支撑从"布尔判定"升级为"**带定位符的三级分级**"，并真正接入 rubric 扣分
3. `research_project` 阶段机接入 `research_writing`，实现"调研产物 → 写作会话 → 回流项目"闭环

### 非目标（明确不做）

- ❌ 不移植 ARS 的 41 个 agent（体量面向专职科研团队，sage 是单用户桌面工具）
- ❌ 不实现 M2.3–M6（既有计划已覆盖，本方案不重复）
- ❌ 不引入 ARS 的 Cron 定时推送（sage 无常驻服务）
- ❌ 不改 `backend/literature/verifiers/` 的 adapter/registry/base 抽象（现有架构干净）
- ❌ 不做 LLM 判定本身（语义判断仍由 skill 侧 LLM 完成，本方案只做确定性结构与计分）

---

## 2. 技术方案

### 2.1 passport v2（断点 A）

**文件**: `backend/literature/passport.py`

schema v1 → v2，manifest 增加三个累积区：

```python
PASSPORT_SCHEMA_VERSION = "2"

manifest = {
    "schema_version": PASSPORT_SCHEMA_VERSION,
    # ... 现有字段不变 ...
    "literature_corpus": [...],      # 语料条目：纳入判据 + 检索式溯源
    "experiment_provenance": [...],  # 实验溯源：配置快照 + 产物哈希
    "claim_audit_results": [...],    # claim 审计：判定 + 定位符 + 语义问题分类
}
```

**向后兼容**：v1 护照仍可 `verify_passport` 通过（新增区块缺失时按空数组处理）。
`verify_passport` 不校验累积区内容，只校验 `files` 哈希清单——这是有意的：
累积区是**导出时快照**，允许独立演进而非破坏性变更。

**新增模块**: `backend/literature/corpus.py`

| 函数 | 签名 | 职责 |
|---|---|---|
| `build_corpus_entries` | `(papers, queries) -> List[Dict[str, Any]]` | 从 `papers.jsonl` + `query_log.jsonl` 构建语料条目 |
| `build_claim_audit` | `(claims, evidence) -> List[Dict[str, Any]]` | 从 `claims.jsonl` + `evidence.jsonl` 构建 claim 审计 |

**corpus entry 形状**：

```python
{
    "corpus_entry_id": "c1",              # 稳定 ID（paper_key 排序后派生）
    "paper_key": "10.1016/j.foo.2024",
    "title": "...",
    "inclusion_criterion": "method_hints: 实验",
    "discovered_by": ["q1", "q2"],         # 关联的 query_log 条目 ID
}
```

**claim audit 形状**（与断点 B 的分级联动）：

```python
{
    "claim_id": "c0001",
    "verdict": "flagged",
    "semantic_class": "direction_mismatch",  # 见 2.2
    "citation_keys": ["10.1016/j.foo.2024"],
    "locators": [{"evidence_id": "e1", "locator": "p.5", "quote": "..."}],
}
```

### 2.2 claim 语义支撑三级分级（断点 B）

**文件**: `backend/literature/support.py`（扩展）+ 新增 `backend/literature/semantics.py`

**三级分级**：

| 级别 | 含义 | rubric 扣分 |
|---|---|---|
| `supported` | 引文片段明确支撑 claim 表述 | 不扣分 |
| `weak` | 引文相关但支撑不完整（缺限定条件/范围不符/无法定位） | 扣 1 分 + issue |
| `contradicted` | 引文与 claim 表述方向相反 | 扣 2 分 + 阻断项 |

**语义问题分类** `semantic_class`：

| 取值 | 判定依据 | 级别 |
|---|---|---|
| `none` | 支撑充分 | supported |
| `partial_scope` | 支撑片段缺 claim 中的限定词（"一定" vs "部分"） | weak |
| `direction_mismatch` | claim 是肯定、片段是否定（或反之） | contradicted |
| `evidence_missing` | claim 声明引用的文献无任何 evidence | weak |
| `unlocatable` | LLM 判定 supported 但未给出可定位的 evidence_refs | weak |

`direction_mismatch` 的判定需要确定性实现，不交给 LLM：

```python
# backend/literature/semantics.py
_NEGATION_MARKERS = ("不", "未", "没有", "并非", "no ", "not ", "never", "without")
_CERTAINTY_MARKERS = ("一定", "必然", "总是", "所有", "全部", "always", "all")

def classify_semantic_class(claim_text: str, quote_text: str) -> str:
    """确定性方向判定：claim 与片段的极性是否一致。"""
```

**Locator 强制**：`apply_claim_support` 现在接受带 `locators` 的 judgment，
若 judgment 声称 `supported` 但无任何 locator → 降级为 `weak` + `semantic_class=unlocatable`。
理由：无法定位的支撑等于没有支撑。

**rubric 接入**：`backend/literature/rubric.py` 的 `_score_logic` 改为按分级扣分：

```python
SUPPORT_LEVELS = {"supported": 0, "weak": 1, "contradicted": 2}
```

- `contradicted` → 进 blocking 集合，issue 文案区分"方向相反"与"不支持"
- `weak` → 不进 blocking，但 issue 列出，且逻辑维度扣 1 分
- `supported` → 不扣分
- `UNRESOLVED`（无法核验）**仍单独按阻断处理**——它比"支撑不足"更严重

### 2.3 research_project ↔ research_writing 接线（断点 C）

**文件**: `backend/research_project/models.py`、`state_machine.py`、`router.py`、
新增 `backend/research_project/links.py`

**阶段扩展**：`ResearchPhase` 增加 `WRITING`：

```
TOPIC_SELECTION → LITERATURE_REVIEW → PLANNING → IMPLEMENTATION → WRITING → OUTPUT
```

`WRITING` 位于 `IMPLEMENTATION` 之后、`OUTPUT` 之前——先有实验/实现产物，再写，再出成果。

**新增表** `research_writing_links`：

```sql
CREATE TABLE IF NOT EXISTS research_writing_links (
    project_id TEXT NOT NULL,
    writing_session_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, writing_session_id)
)
```

**新增 API** `backend/research_project/router.py`：

| 端点 | 方法 | 作用 |
|---|---|---|
| `/projects/{id}/writing-session` | POST | 由项目创建/绑定写作会话，自动注入 passport_dir |
| `/projects/{id}/writing-session` | GET | 查询绑定的写作会话 |

**passport_dir 自动解析**：新增 `backend/research_project/links.py` 的
`resolve_passport_dir(project, workspace_path)`：
在 `<workspace_path>/.sage/` 下按 `passport` 目录约定查找最近的护照目录。
找不到时返回明确错误而非让用户手工拼路径。

**回流**：`WRITING → OUTPUT` 转换时，把写作会话的 `final.md` 摘要与 rubric 分数写入
`PhaseRecord.output`，使项目视图能看到"这篇论文写了什么、得分多少"。

---

## 3. 实施步骤

### Task 1: claim 语义分级内核

**Files:**
- Create: `backend/literature/semantics.py`
- Test: `backend/tests/unit/test_literature_semantics.py`

**Interfaces:**
- Consumes: 无（纯函数模块）
- Produces:
  - `classify_semantic_class(claim_text: str, quote_text: str) -> str`
  - `SUPPORT_LEVELS: Dict[str, int]`
  - `level_for_verdict(verdict: str) -> str`（映射到 `supported`/`weak`/`contradicted`）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_literature_semantics.py
from backend.literature.semantics import (
    classify_semantic_class,
    level_for_verdict,
)


def test_direction_mismatch_detected():
    claim = "该方法在所有数据集上都显著提升"
    quote = "该方法在部分数据集上并未显著提升"
    assert classify_semantic_class(claim, quote) == "direction_mismatch"


def test_aligned_polarity_is_none():
    claim = "该方法在部分数据集上显著提升"
    quote = "该方法在部分数据集上显著提升"
    assert classify_semantic_class(claim, quote) == "none"


def test_level_for_verdict():
    assert level_for_verdict("supported") == "supported"
    assert level_for_verdict("flagged") == "weak"
    assert level_for_verdict("unsupported") == "contradicted"
    assert level_for_verdict("unclear") == "weak"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_semantics.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'backend.literature.semantics'`

- [ ] **Step 3: 实现**

```python
# backend/literature/semantics.py
"""claim 语义支撑的确定性分级（Level 3c）。

LLM 负责判断"相关不相关"，本模块负责确定性判定"方向是否相反"与"定位是否充分"，
使 rubric 能够对语义问题真正扣分，而不是只统计 verdict 计数。
"""

from __future__ import annotations

from typing import Dict

SUPPORT_LEVELS: Dict[str, int] = {
    "supported": 0,
    "weak": 1,
    "contradicted": 2,
}

_NEGATION_MARKERS = ("不", "未", "没有", "并非", "no ", "not ", "never", "without")
_CERTAINTY_MARKERS = ("一定", "必然", "总是", "所有", "全部", "always", "all")

_VERDICT_TO_LEVEL: Dict[str, str] = {
    "supported": "supported",
    "flagged": "weak",
    "unclear": "weak",
    "unsupported": "contradicted",
    "unresolved": "weak",
    "unverified": "weak",
}


def level_for_verdict(verdict: str) -> str:
    """把 claim verdict 映射到三级支撑级别。未知 verdict 按 weak 处理。"""
    return _VERDICT_TO_LEVEL.get(str(verdict or "").strip().lower(), "weak")


def _has_negation(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _NEGATION_MARKERS)


def _has_certainty(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _CERTAINTY_MARKERS)


def classify_semantic_class(claim_text: str, quote_text: str) -> str:
    """判定 claim 与引文片段的语义关系类别。

    返回 ``none`` / ``partial_scope`` / ``direction_mismatch``。
    """
    claim = str(claim_text or "")
    quote = str(quote_text or "")
    if not claim.strip() or not quote.strip():
        return "partial_scope"
    if _has_negation(quote) != _has_negation(claim):
        return "direction_mismatch"
    if _has_certainty(claim) and not _has_certainty(quote):
        return "partial_scope"
    return "none"
```

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_semantics.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: 提交**

```bash
git add backend/literature/semantics.py backend/tests/unit/test_literature_semantics.py
git commit -m "feat(literature): claim 语义支撑确定性分级内核"
```

---

### Task 2: L3b 接入 locator 与三级分级

**Files:**
- Modify: `backend/literature/support.py`
- Test: `backend/tests/unit/test_literature_claim_support_grading.py`

**Interfaces:**
- Consumes: `backend.literature.semantics.classify_semantic_class`,
  `backend.literature.semantics.level_for_verdict`
- Produces:
  - `apply_claim_support(claims, judgments)` — 行为扩展（见下）
  - `summarize_claim_support(claims)` — 扩展：额外返回 `levels` 键

**judgment 输入形状扩展**：

```json
{
  "claim_id": "c0001",
  "support": "supported",
  "rationale": "...",
  "evidence_refs": ["e1"],
  "locators": [{"evidence_id": "e1", "locator": "p.5", "quote": "片段原文"}]
}
```

**行为变更**：

1. judgment 声称 `supported` 但 `locators` 为空 → 降级 `flagged`，`notes` 追加 `semantic_class=unlocatable`
2. `locators[].quote` 与 claim 文本方向相反 → `verdict` 改为 `unsupported`，
   `notes` 追加 `semantic_class=direction_mismatch`
3. `Claim.notes` 追加结构化标记 `[semantic:xxx] [level:xxx]`，
   便于 rubric 与 passport 解析（不破坏既有自由文本 notes）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_literature_claim_support_grading.py
from backend.literature.pipeline_models import Claim, ClaimVerdict
from backend.literature.support import apply_claim_support, summarize_claim_support


def _claim(claim_id="c0001"):
    return Claim(
        claim_id=claim_id,
        section="intro",
        text="该方法在所有数据集上都显著提升",
        citation_keys=("k1",),
        verdict=ClaimVerdict.UNVERIFIED,
    )


def test_supported_without_locator_downgrades_to_weak():
    out = apply_claim_support(
        [_claim()],
        [{"claim_id": "c0001", "support": "supported", "rationale": "相关"}],
    )
    assert out[0].verdict == ClaimVerdict.FLAGGED
    assert "[level:weak]" in out[0].notes


def test_direction_mismatch_downgrades_to_unsupported():
    out = apply_claim_support(
        [_claim()],
        [
            {
                "claim_id": "c0001",
                "support": "supported",
                "rationale": "相关",
                "locators": [
                    {
                        "evidence_id": "e1",
                        "locator": "p.5",
                        "quote": "该方法在部分数据集上并未显著提升",
                    }
                ],
            }
        ],
    )
    assert out[0].verdict == ClaimVerdict.UNSUPPORTED
    assert "[semantic:direction_mismatch]" in out[0].notes


def test_aligned_locator_keeps_supported():
    out = apply_claim_support(
        [_claim()],
        [
            {
                "claim_id": "c0001",
                "support": "supported",
                "rationale": "支撑",
                "locators": [
                    {
                        "evidence_id": "e1",
                        "locator": "p.5",
                        "quote": "该方法在所有数据集上都显著提升",
                    }
                ],
            }
        ],
    )
    assert out[0].verdict == ClaimVerdict.SUPPORTED


def test_summary_includes_levels():
    out = apply_claim_support(
        [_claim()],
        [{"claim_id": "c0001", "support": "flagged", "rationale": "存疑"}],
    )
    summary = summarize_claim_support(out)
    assert summary["levels"]["weak"] == 1
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_claim_support_grading.py -v`
Expected: FAIL — `AssertionError`（当前实现不降级、不含 levels）

- [ ] **Step 3: 实现**

修改 `backend/literature/support.py`：

```python
import re

from backend.literature.semantics import classify_semantic_class, level_for_verdict

_SEMANTIC_RE = re.compile(r"\[semantic:([a-z_]+)\]")
_LEVEL_RE = re.compile(r"\[level:([a-z_]+)\]")


def _extract_locators(judgment: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = judgment.get("locators") or []
    if not isinstance(raw, (list, tuple)):  # noqa: UP038 — py38 兼容
        raise ValueError("claim judgment 的 locators 必须是数组")
    result = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("locator 必须是对象")
        evidence_id = str(item.get("evidence_id") or "").strip()
        if not evidence_id:
            raise ValueError("locator 缺少 evidence_id")
        result.append(
            {
                "evidence_id": evidence_id,
                "locator": str(item.get("locator") or "").strip() or None,
                "quote": str(item.get("quote") or "").strip() or None,
            }
        )
    return result


def _apply_locators(
    claim: Claim, judgment: Dict[str, Any], locators: List[Dict[str, Any]]
) -> Tuple[str, str]:
    """返回 (verdict, semantic_class)。"""
    verdict = str(judgment.get("support") or "").strip().lower()
    semantic_class = "none"

    if verdict == ClaimVerdict.SUPPORTED:
        if not locators:
            return ClaimVerdict.FLAGGED, "unlocatable"
        for item in locators:
            quote = item.get("quote")
            if not quote:
                continue
            semantic_class = classify_semantic_class(claim.text, quote)
            if semantic_class == "direction_mismatch":
                return ClaimVerdict.UNSUPPORTED, semantic_class
            if semantic_class != "none":
                return ClaimVerdict.FLAGGED, semantic_class
    return verdict, semantic_class
```

在 `apply_claim_support` 的循环内，构造新 `Claim` 时追加结构化标记：

```python
verdict, semantic_class = _apply_locators(claim, judgment, locators)
extra_notes = []
if semantic_class == "unlocatable":
    extra_notes.append("缺少可定位引用")
if semantic_class == "direction_mismatch":
    extra_notes.append("引文与主张方向相反")
notes = "；".join(part for part in (claim.notes, "；".join(extra_notes)) if part)
marks = "[semantic:{}] [level:{}]".format(
    semantic_class, level_for_verdict(verdict)
)
notes = "{}；{}".format(notes, marks) if notes else marks
```

`summary_claim_support` 增加 `levels` 统计：

```python
def summarize_claim_support(claims: Sequence[Claim]) -> Dict[str, int]:
    summary: Dict[str, int] = {}
    levels: Dict[str, int] = {}
    for claim in claims:
        summary[claim.verdict] = summary.get(claim.verdict, 0) + 1
        level = level_for_verdict(claim.verdict)
        levels[level] = levels.get(level, 0) + 1
    result = dict(summary)
    result["levels"] = levels
    return result
```

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_claim_support_grading.py backend/tests/unit/test_literature_claims.py -v`
Expected: PASS（既有 claims 测试不回归）

- [ ] **Step 5: 提交**

```bash
git add backend/literature/support.py backend/tests/unit/test_literature_claim_support_grading.py
git commit -m "feat(literature): L3b 接入 locator 强制与三级语义分级"
```

---

### Task 3: rubric 对 weak / contradicted 真正扣分

**Files:**
- Modify: `backend/literature/rubric.py`
- Test: `backend/tests/unit/test_literature_rubric_grading.py`

**Interfaces:**
- Consumes: `backend.literature.semantics.level_for_verdict`
- Produces: 无新公开符号（`_score_logic` 行为变更）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_literature_rubric_grading.py
from backend.literature.pipeline_models import Claim, ClaimVerdict, Outline, OutlineSection
from backend.literature.rubric import _score_logic


def _outline():
    return Outline(title="t", sections=(OutlineSection(id="s1", title="引言"),))


def test_weak_claims_produce_issue():
    claims = [
        Claim(
            claim_id="c1",
            section="intro",
            text="x",
            citation_keys=("k1",),
            verdict=ClaimVerdict.FLAGGED,
        )
    ]
    score, issues = _score_logic(_outline(), "引言\n正文内容足够长", claims)
    assert any("支撑不充分" in issue for issue in issues)


def test_contradicted_claims_are_blocking():
    claims = [
        Claim(
            claim_id="c1",
            section="intro",
            text="x",
            citation_keys=("k1",),
            verdict=ClaimVerdict.UNSUPPORTED,
        )
    ]
    score, issues = _score_logic(_outline(), "引言\n正文内容足够长", claims)
    assert any("方向相反" in issue or "不支持" in issue for issue in issues)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_rubric_grading.py -v`
Expected: FAIL — 当前 `_score_logic` 不产生"支撑不充分"issue

- [ ] **Step 3: 实现**

修改 `backend/literature/rubric.py` 的 `_score_logic`，把 blocking 判定与扣分改为分级：

```python
from backend.literature.semantics import level_for_verdict

contradicted = [
    claim for claim in claims if level_for_verdict(claim.verdict) == "contradicted"
]
weak = [claim for claim in claims if level_for_verdict(claim.verdict) == "weak"]
unresolved = [
    claim for claim in claims if claim.verdict == ClaimVerdict.UNRESOLVED
]

if unresolved:
    issues.append("存在 {} 条无法核验的主张".format(len(unresolved)))
elif contradicted:
    issues.append(
        "存在 {} 条与引文方向相反或不被支持的主张".format(len(contradicted))
    )
elif claims:
    score += 2

if weak:
    issues.append(
        "存在 {} 条支撑不充分的主张（引文存在但支撑不完整）".format(len(weak))
    )
else:
    score += 1
```

注意：`UNRESOLVED`（无法核验）原本进 blocking，改造后 `level_for_verdict("unresolved")`
返回 `"weak"`，但它比"支撑不足"更严重，因此**必须**保留上面的显式单独分支。

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_rubric_grading.py backend/tests/unit/test_literature_review.py -v`
Expected: PASS（既有 review 测试不回归）

- [ ] **Step 5: 提交**

```bash
git add backend/literature/rubric.py backend/tests/unit/test_literature_rubric_grading.py
git commit -m "feat(literature): rubric 逻辑维度按三级分级扣分"
```

---

### Task 4: passport v2 证据累积区

**Files:**
- Modify: `backend/literature/passport.py`
- Create: `backend/literature/corpus.py`
- Test: `backend/tests/unit/test_literature_passport_v2.py`

**Interfaces:**
- Consumes: `backend.literature.run_store.read_jsonl`（若存在；否则直接读 jsonl）
- Produces:
  - `backend.literature.corpus.build_corpus_entries(papers, queries) -> List[Dict[str, Any]]`
  - `backend.literature.corpus.build_claim_audit(claims, evidence) -> List[Dict[str, Any]]`
  - `manifest["literature_corpus"] / ["experiment_provenance"] / ["claim_audit_results"]`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_literature_passport_v2.py
from backend.literature.corpus import build_claim_audit, build_corpus_entries
from backend.literature.pipeline_models import Claim, ClaimVerdict, EvidenceRecord


def test_corpus_entries_link_queries():
    papers = [{"paper_key": "k1", "title": "T"}]
    queries = [{"query_id": "q1", "paper_keys": ["k1"]}]
    entries = build_corpus_entries(papers, queries)
    assert entries[0]["paper_key"] == "k1"
    assert entries[0]["discovered_by"] == ["q1"]


def test_claim_audit_carries_locators():
    claims = [
        Claim(
            claim_id="c0001",
            section="intro",
            text="x",
            citation_keys=("k1",),
            verdict=ClaimVerdict.SUPPORTED,
            notes="[semantic:none] [level:supported]",
        )
    ]
    evidence = [
        EvidenceRecord(
            evidence_id="e1",
            paper_key="k1",
            kind="result",
            text="片段",
            locator="p.5",
            quote="片段",
        )
    ]
    audit = build_claim_audit(claims, evidence)
    assert audit[0]["claim_id"] == "c0001"
    assert audit[0]["semantic_class"] == "none"
    assert audit[0]["locators"][0]["evidence_id"] == "e1"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_passport_v2.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'backend.literature.corpus'`

- [ ] **Step 3: 实现 corpus.py**

```python
# backend/literature/corpus.py
"""passport v2 的证据累积区构建。

把 passport 从"文件哈希清单"升级为"跨阶段证据载体"：
- ``literature_corpus``：纳入判据 + 检索式溯源
- ``experiment_provenance``：实验配置快照 + 产物哈希
- ``claim_audit_results``：判定 + 定位符 + 语义问题分类
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

_SEMANTIC_RE = re.compile(r"\[semantic:([a-z_]+)\]")


def build_corpus_entries(
    papers: Sequence[Dict[str, Any]], queries: Sequence[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """构建语料条目。``discovered_by`` 依据 query_log 中的检索结果关联。"""
    by_key: Dict[str, Dict[str, Any]] = {}
    for paper in papers:
        if not isinstance(paper, dict):
            continue
        key = str(paper.get("paper_key") or "").strip()
        if not key:
            continue
        by_key[key] = paper

    discovered: Dict[str, List[str]] = {}
    for query in queries:
        if not isinstance(query, dict):
            continue
        query_id = str(query.get("query_id") or "").strip()
        if not query_id:
            continue
        for key in query.get("paper_keys") or []:
            key_text = str(key).strip()
            if key_text:
                discovered.setdefault(key_text, []).append(query_id)

    entries: List[Dict[str, Any]] = []
    for index, key in enumerate(sorted(by_key), start=1):
        paper = by_key[key]
        entries.append(
            {
                "corpus_entry_id": "c{}".format(index),
                "paper_key": key,
                "title": str(paper.get("title") or "").strip(),
                "inclusion_criterion": str(
                    paper.get("inclusion_criterion") or paper.get("reason") or ""
                ).strip(),
                "discovered_by": sorted(set(discovered.get(key, []))),
            }
        )
    return entries


def build_claim_audit(
    claims: Sequence[Any], evidence: Sequence[Any]
) -> List[Dict[str, Any]]:
    """构建 claim 审计条目，含语义分类与证据定位符。"""
    by_paper: Dict[str, List[Any]] = {}
    for record in evidence:
        key = getattr(record, "paper_key", None)
        if key:
            by_paper.setdefault(str(key), []).append(record)

    audit: List[Dict[str, Any]] = []
    for claim in claims:
        notes = str(getattr(claim, "notes", "") or "")
        match = _SEMANTIC_RE.search(notes)
        semantic_class = match.group(1) if match else "none"
        locators: List[Dict[str, Any]] = []
        for key in getattr(claim, "citation_keys", ()) or ():
            for record in by_paper.get(str(key), []):
                locators.append(
                    {
                        "evidence_id": getattr(record, "evidence_id", ""),
                        "locator": getattr(record, "locator", None),
                        "quote": getattr(record, "quote", None),
                    }
                )
        audit.append(
            {
                "claim_id": getattr(claim, "claim_id", ""),
                "verdict": getattr(claim, "verdict", ""),
                "semantic_class": semantic_class,
                "citation_keys": list(getattr(claim, "citation_keys", ()) or ()),
                "locators": locators,
            }
        )
    return audit
```

- [ ] **Step 4: passport.py 接入**

`backend/literature/passport.py`：
- `PASSPORT_SCHEMA_VERSION = "1"` → `"2"`
- 在 manifest 构造处增加三个累积区：

```python
from .corpus import build_claim_audit, build_corpus_entries

papers = list(read_jsonl(run_dir / "papers.jsonl"))
queries = list(read_jsonl(run_dir / "query_log.jsonl"))
claims = list(read_jsonl(run_dir / "claims.jsonl"))
evidence = list(read_jsonl(run_dir / "evidence.jsonl"))

manifest: Dict[str, Any] = {
    # ... 现有字段 ...
    "literature_corpus": build_corpus_entries(papers, queries),
    "experiment_provenance": _experiment_provenance(run_dir),
    "claim_audit_results": build_claim_audit(claims, evidence),
}
```

`_experiment_provenance` 采集运行目录下可选的 `provenance/` 目录
（`backend/literature/pipeline/` 已写 provenance/<stage>/），缺省返回 `[]`：

```python
def _experiment_provenance(run_dir: Path) -> List[Dict[str, Any]]:
    """采集各阶段 provenance 产物哈希（缺省为空列表）。"""
    provenance_dir = run_dir / "provenance"
    if not provenance_dir.is_dir():
        return []
    entries: List[Dict[str, Any]] = []
    for stage_dir in sorted(p for p in provenance_dir.iterdir() if p.is_dir()):
        for artifact in sorted(stage_dir.glob("*.json")):
            entries.append(
                {
                    "stage": stage_dir.name,
                    "artifact": artifact.name,
                    "sha256": _sha256(artifact),
                    "bytes": artifact.stat().st_size,
                }
            )
    return entries
```

**实施注意**：`papers.jsonl` / `claims.jsonl` / `evidence.jsonl` 的实际形状需先确认
（papers 用 `paper_record_from_dict`，claims 用 `claim_from_dict`，evidence 用 `evidence_from_dict`）。
若文件不存在，`read_jsonl` 应返回空列表而非抛错——累积区必须容忍缺文件。

- [ ] **Step 5: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_passport_v2.py backend/tests/unit/test_literature_passport.py -v`
Expected: PASS（既有 passport 测试不回归）

- [ ] **Step 6: 提交**

```bash
git add backend/literature/passport.py backend/literature/corpus.py backend/tests/unit/test_literature_passport_v2.py
git commit -m "feat(literature): passport v2 证据累积区（语料/实验溯源/claim 审计）"
```

---

### Task 5: research_project 接线 research_writing

**Files:**
- Modify: `backend/research_project/models.py`
- Modify: `backend/research_project/store.py`
- Modify: `backend/research_project/router.py`
- Modify: `backend/research_project/state_machine.py`
- Create: `backend/research_project/links.py`
- Test: `backend/tests/research_project/test_writing_links.py`

**Interfaces:**
- Consumes: `backend.research_writing.store.WritingSessionRepository.create(session)`（写入会话）
- Produces:
  - `backend.research_project.models.ResearchPhase.WRITING`
  - `backend.research_project.links.resolve_passport_dir(project, workspace_path) -> Optional[str]`
  - `backend.research_project.links.bind_writing_session(project_id, writing_session_id) -> None`
  - `backend.research_project.links.get_bound_session(project_id) -> Optional[str]`
  - `POST /api/v1/research/projects/{project_id}/writing-session`
  - `GET  /api/v1/research/projects/{project_id}/writing-session`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/research_project/test_writing_links.py
from backend.research_project.links import resolve_passport_dir


def test_resolve_passport_dir_finds_latest(tmp_path):
    run_root = tmp_path / ".sage" / "literature" / "run-001" / "export" / "passport"
    run_root.mkdir(parents=True)
    (run_root / "manifest.json").write_text("{}", encoding="utf-8")
    assert resolve_passport_dir(None, str(tmp_path)) == str(run_root)


def test_resolve_passport_dir_returns_none(tmp_path):
    assert resolve_passport_dir(None, str(tmp_path)) is None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/research_project/test_writing_links.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'backend.research_project.links'`

- [ ] **Step 3: 实现 links.py**

```python
# backend/research_project/links.py
"""research_project ↔ research_writing 的桥接。

解决两个模块此前完全未接线的问题：调研产物无法自动流入写作会话，
写作结果也无法回流到项目阶段机。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional


def resolve_passport_dir(project: Any, workspace_path: str) -> Optional[str]:
    """在 ``<workspace_path>/.sage/`` 下定位最近导出的护照目录。

    搜索 ``**/passport``（要求含 manifest.json），按 mtime 倒序取最新。
    找不到返回 None，由调用方给出明确错误而非让用户手工拼路径。
    """
    root = Path(workspace_path).expanduser().resolve() / ".sage"
    if not root.is_dir():
        return None
    candidates = [
        path
        for path in root.rglob("passport")
        if path.is_dir() and (path / "manifest.json").is_file()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return str(candidates[0])
```

**注**：`resolve_passport_dir` 第一参数 `project` 保留但暂未使用——
后续 M2.3 若需要按项目筛选护照再启用；现在显式接收以避免签名变更。

- [ ] **Step 4: 扩展 ResearchPhase**

`backend/research_project/models.py`：

```python
class ResearchPhase(str, Enum):
    TOPIC_SELECTION = "topic_selection"
    LITERATURE_REVIEW = "literature_review"
    PLANNING = "planning"
    IMPLEMENTATION = "implementation"
    WRITING = "writing"
    OUTPUT = "output"
```

同步更新 `PHASE_ORDER`，把 `WRITING` 插在 `IMPLEMENTATION` 与 `OUTPUT` 之间。

**同步更新 `backend/research_project/state_machine.py`** 的合法转换表：
允许 `IMPLEMENTATION → WRITING` 与 `WRITING → OUTPUT`。

- [ ] **Step 5: store 增表 + 绑定接口**

`backend/research_project/store.py` 的 `ensure_schema` 增加：

```sql
CREATE TABLE IF NOT EXISTS research_writing_links (
    project_id TEXT NOT NULL,
    writing_session_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, writing_session_id)
)
```

并在 repository 类增加 `bind_writing_session` / `get_bound_writing_session` 方法
（沿用既有 `_transaction()` 守卫与 `_now_iso()` 时间戳）。

- [ ] **Step 6: router 增端点**

`backend/research_project/router.py` 增加两个端点（见 Interfaces）。
POST 端点逻辑：
1. 读项目
2. `resolve_passport_dir(project, project.workspace_path)`
3. 找不到 → 400，消息指明"尚未导出文献护照，请先运行 literature export"
4. 找到 → 调 `WritingSessionRepository.create(...)` 建会话，
   `passport_dir` 填解析结果，`template_id` 留空（后续由 M2.2 模板选择填充）
5. `bind_writing_session(project.id, session.id)`
6. 返回 session DTO

- [ ] **Step 7: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/research_project/ -v`
Expected: PASS（既有 research_project 测试不回归）

- [ ] **Step 8: 提交**

```bash
git add backend/research_project/ backend/tests/research_project/test_writing_links.py
git commit -m "feat(research): research_project 接入 research_writing（WRITING 阶段 + 护照解析）"
```

---

### Task 6: CLI 暴露与文档

**Files:**
- Modify: `backend/literature/cli.py`
- Modify: `backend/literature/README.md`
- Create: `docs/technical/187-research-pipeline-evidence-loop.md`
- Modify: `docs/technical/README.md`（章节目录）
- Test: `backend/tests/unit/test_literature_cli_corpus.py`

**Interfaces:**
- Consumes: Task 4 的 `build_corpus_entries` / `build_claim_audit`
- Produces: CLI 子命令 `corpus-summary`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/unit/test_literature_cli_corpus.py
import subprocess
import sys


def test_corpus_summary_cli_exists():
    result = subprocess.run(
        [sys.executable, "-m", "backend.literature.cli", "--help"],
        capture_output=True,
        text=True,
    )
    assert "corpus-summary" in result.stdout
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_cli_corpus.py -v`
Expected: FAIL — 输出中无 `corpus-summary`

- [ ] **Step 3: 实现 CLI 子命令**

`backend/literature/cli.py` 的 `_build_parser()` 增加：

```python
corpus = sub.add_parser(
    "corpus-summary", help="输出语料与 claim 审计摘要（passport v2 累积区预览）"
)
corpus.add_argument("--run-dir", required=True, help="文献运行目录")
```

对应处理函数读取 `papers.jsonl` / `query_log.jsonl` / `claims.jsonl` / `evidence.jsonl`，
调用 Task 4 的两个构建函数，打印 JSON。

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_literature_cli_corpus.py -v`
Expected: PASS

- [ ] **Step 5: 文档**

- `backend/literature/README.md`：补充 passport v2 三累积区说明 + `corpus-summary` 用法
- 新建 `docs/technical/187-research-pipeline-evidence-loop.md`：
  按项目文档规范写"背景与目标 / 架构 / 产物契约 / 使用流程"
- 更新 `docs/technical/README.md` 章节目录（新增一行，编号需先确认未被占用）

- [ ] **Step 6: 提交**

```bash
git add backend/literature/cli.py backend/literature/README.md backend/tests/unit/test_literature_cli_corpus.py docs/technical/
git commit -m "docs(literature): passport v2 累积区 CLI 与技术文档"
```

---

## 4. 验证与门禁

实施完成后必须全绿：

```bash
# 单元测试（本次改动相关）
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_literature_semantics.py \
  backend/tests/unit/test_literature_claim_support_grading.py \
  backend/tests/unit/test_literature_rubric_grading.py \
  backend/tests/unit/test_literature_passport_v2.py \
  backend/tests/unit/test_literature_passport.py \
  backend/tests/unit/test_literature_claims.py \
  backend/tests/unit/test_literature_review.py \
  backend/tests/unit/test_literature_cli_corpus.py \
  backend/tests/research_project/ -v

# 后端全量（防回归）
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests -q

# ruff
/home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check backend/

# py38 兼容（win7 分支需过严格版）
python3 scripts/check_py38_compat.py backend/

# 架构棘轮（新增文件需登记或确认不在监控范围）
node scripts/architecture-check.mjs
```

**棘轮说明**：`architecture-baseline.json` 当前**不含** `backend/literature/` 与
`backend/research_*` 的条目（已实测确认），因此本次新增文件
（`backend/literature/semantics.py`、`backend/literature/corpus.py`、
`backend/research_project/links.py`）**不需要**更新基线。
但 `backend/main.py` 若因新增 router 接线而增长，需更新基线行数。

## 5. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| passport schema v1→v2 破坏下游消费方 | 中 | v1 护照仍可 `verify_passport` 通过；累积区缺失按空数组处理 |
| `_score_logic` 语义分级改变既有 rubric 分数 | 中 | Task 3 强制跑 `test_literature_review.py` 回归；分数变化需在 PR 说明中标注 |
| `direction_mismatch` 确定性判定误报 | 中 | 仅在 claim 与 quote 极性明确相反时判定；片段无 quote 时不判定（降级为 weak 而非 contradicted） |
| `resolve_passport_dir` 扫错护照（多运行目录） | 低 | 按 mtime 取最新；后续可按 project 过滤 |
| py38 兼容 | 中 | 用 `Tuple`/`List`/`Dict` 而非内置泛型；`isinstance(x, (list, tuple))` 加 `# noqa: UP038` |
| win7 分支同步 | 中 | 完成后需 cherry-pick 到 `release/win7` 并过 `check_py38_compat.py` 严格版 |

## 6. 与后续里程碑的衔接

本方案完成后，既有计划 `2026-11-30_academic-research-optimization.md` 的 M2.3–M6
可获得以下新基础：

- **M2.3 SectionWriter** → 可用 passport v2 的 `claim_audit_results` 作为每节写作的
  证据约束输入（写作时直接读结构化审计，不必重解析 jsonl）
- **M2.4 DraftAssembler** → 可用三级支撑级别做装配时的完整性门禁
- **M3 审稿** → 魔鬼代言人可直接消费 `contradicted` 类 claim 作为攻击素材
- **M4 综述筛选** → `literature_corpus` 的 `inclusion_criterion` 与 `discovered_by`
  是 PRISMA 流程统计的天然输入

## 7. 参考

| 关注点 | 参考路径 |
|---|---|
| Material Passport Schema 9 | `/home/fz/project/academic/academic-research-skills/shared/contracts/passport/` |
| claim_standing 契约 | `/home/fz/project/academic/academic-research-skills/shared/contracts/claim_standing/` |
| claim 一致性检查脚本 | `/home/fz/project/academic/academic-research-skills/scripts/check_claim_audit_consistency.py` |
| 既有优化计划 | `docs/plans/2026-11-30_academic-research-optimization.md` |
| 既有文献计划 | `docs/plans/2026-11-29_literature-pipeline-enhancement.md` |
