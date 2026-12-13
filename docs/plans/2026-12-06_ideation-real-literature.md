# 科研流水线 P2-1：选题真实文献（RQ Brief 种子文献对照真实文献池核验）

> 2026-12-06 · feat/ideation-real-literature
> 前序：P0-1 §190、P0-2 §191（文献 run API）、P0-3 §192（产物链/护照）、P0-4 §193、P1-1 §194、P1-2 §195、P1-3 §197
> 审计结论：`SeedLiterature` 注释自述「M1 由 LLM 生成'建议检索关键词'，不保证为真实文献；
> 后续 M2 接入真实文献流水线后标注 is_verified」——本 PR 即该 M2：种子文献对照
> workspace 内真实文献池做**确定性核验**，不再只是 LLM 猜测。

---

## 背景与目标

选题对话 finalize 生成的 `seed_literature` 完全来自 LLM 想象：标题可能是虚构的、
作者/年份/URL 基本缺失。而 workspace 里往往已有真实文献池（`literature_runs/*/papers.jsonl`
与导出的护照 `papers.jsonl`）。本 PR：

- **T1 模型**：`SeedLiterature` 增加 `is_verified: bool = False`、
  `verified_paper_key: Optional[str]`、`verified_url: Optional[str]`（默认值，向后兼容）。
- **T2 文献池收集**（`backend/research_ideation/literature_verify.py` 新模块）：
  `collect_workspace_papers(workspace_path)` —— 扫描
  `<workspace>/.sage/literature_runs/*/papers.jsonl` 与 `**/passport/papers.jsonl`，
  容错（目录缺失/坏行跳过），按 `paper_key`/title 去重。
- **T3 确定性核验**：`verify_seeds(seeds, papers)`：
  - 标题归一（小写、去标点空白）后按 token 包含/相似度匹配（阈值 0.6，
    或归一后一方包含另一方且长度 ≥ 8）；
  - 命中 → 用真实条目的 title/authors/year/url 替换并标 `is_verified=True`
    （`verified_paper_key`/`verified_url`）；未命中保留原样标未核验。
- **T4 Agent 接线**：`finalize` 生成 brief 后，若 `session.workspace_id` 存在 →
  收集文献池并核验；无 workspace 或文献池为空 → 全部未核验（行为兼容）。
- **T5 REST/DTO**：`SeedLiteratureDTO` 增加 `is_verified/verified_paper_key/verified_url`；
  前端类型与 IdeationStage 显示「已核验/未核验」徽标（已核验展示真实 URL 链接）。
- **T6 测试 + 文档 §198**。

### 非目标

- 联网检索核验（浏览器管线属于文献 run 流程；此处只对照**已收集**的真实文献池）
- 自动把未核验种子写入文献 run
- 相似度语义模型（用确定性 token 匹配，可后续升级 embedding）

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/research_ideation/models.py` | SeedLiterature +3 字段（默认值） |
| `backend/research_ideation/literature_verify.py`（新） | 文献池收集 + 标题匹配 + verify_seeds |
| `backend/research_ideation/agent.py` | finalize 后核验接线 |
| `backend/research_ideation/router.py` | SeedLiteratureDTO 扩展 |
| `backend/tests/unit/test_research_ideation/test_literature_verify.py`（新） | 收集/匹配/核验/兼容 |
| `src/features/research-ideation/types.ts` | SeedLiterature 类型扩展 |
| `src/features/research-workspace/stages/IdeationStage.tsx` | 核验徽标 + 真实链接 |
| `docs/technical/198-ideation-real-literature.md` + README | 文档 §198 |

---

## 技术方案

### 1. 标题归一与匹配

```python
def _normalize_title(title: str) -> str:
    # 小写 + 去标点 + 空白折叠
def _match_score(a: str, b: str) -> float:
    # token 集合 Jaccard；或一方包含另一方（长度≥8）→ 1.0

MATCH_THRESHOLD = 0.6

def match_paper(title, papers) -> Optional[dict]:
    # 取 score 最高且 ≥ 阈值的真实条目
```

### 2. 文献池收集

```python
def collect_workspace_papers(workspace_path: str) -> List[Dict[str, Any]]:
    root = Path(workspace_path).expanduser() / ".sage"
    rows = []
    for path in sorted(root.glob("literature_runs/*/papers.jsonl")):  # 直接产物
        rows += read_jsonl(path)（容错）
    for path in sorted(root.glob("**/passport/papers.jsonl")):        # 导出口径
        rows += read_jsonl(path)（容错，避免重复：按 paper_key/title 去重）
    return 去重(rows)
```

- 只读不写；任何 OSError/ValueError 记 warning 并跳过。

### 3. verify_seeds

```python
def verify_seeds(seeds, papers) -> Tuple[SeedLiterature, ...]:
    # 每 seed：按归一标题匹配；命中 → replace(title=/authors=/year=/url=,
    #   is_verified=True, verified_paper_key=row.get("paper_key"), verified_url=row.get("url"))
    # 未命中 → replace(seed, is_verified=False)
```

### 4. agent.finalize

```python
brief = await self._generate_brief(session)
if session.workspace_id:
    papers = collect_workspace_papers(session.workspace_id)
    if papers:
        brief = replace(brief, seed_literature=verify_seeds(brief.seed_literature, papers))
```

### 5. 前端

- types：`SeedLiterature { ... is_verified?: boolean; verified_paper_key?: string | null; verified_url?: string | null }`
- IdeationStage：种子条目显示徽标（已核验=primary / 未核验=muted）；
  已核验且有 URL → `<a href>` 新窗口打开。

### 6. 测试

- `collect_workspace_papers`：runs 树 + passport 双来源、坏行容错、去重。
- `verify_seeds`：精确/大小写标点差异/包含匹配/无匹配/多候选取最高分。
- `agent.finalize`：fake LLM 返回 JSON brief + workspace fixture（papers.jsonl）
  → 命中种子 `is_verified=True` 且字段被真实值替换；无 workspace → 全部未核验。
- 回归：research_ideation 既有测试、research_pipeline 全套、IPC contract。

### 7. 文档 §198

`docs/technical/198-ideation-real-literature.md`；README 增行，范围 15-197 → 15-198。

---

## 实施步骤

- [x] T1：models + literature_verify（收集/匹配/核验）+ 测试
- [x] T2：agent.finalize 接线 + 测试
- [x] T3：router DTO + 前端类型/IdeationStage + 前端测试
- [x] T4：全量验证（pytest/ruff/py38；vitest/tsc/eslint/prettier/arch）+ 文档 §198

---

## 风险

| 风险 | 应对 |
|---|---|
| 标题匹配误报（相似但不同论文） | 阈值 0.6 + 包含规则需长度 ≥8；未命中宁可不标 |
| workspace 很大时扫描慢 | 只 glob 两个已知路径模式；文件数有限（run 数量级） |
| ruff/py38 兼容 | 不用 3.10+ 语法；沿用 `# noqa: UP017` 风格 |
| win7 同步 | research_ideation 两端都有，直接 cherry-pick；文档编号顺延 |
