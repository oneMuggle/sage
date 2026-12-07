# 科研流水线 P2-2：评测基准（质量门禁带标签样例集 + 确定性评分）

> 2026-12-07 · feat/research-benchmark
> 前序：P0-1 §190、P0-2 §191、P0-3 §192、P0-4 §193、P1-1 §194（引用接地）、
> P1-2 §195（审稿证据绑定）、P1-3 §197（修订补丁）、P2-1 §198（种子文献核验）
> 审计结论：P0–P2 建了四类确定性质量门禁（诚信判定解析/引用接地/审稿证据绑定/
> 修订补丁应用），但只有零散单测，没有**带标签的样例集与可度量的评测分数**——
> 门禁语义一旦回归，只有靠某个特定单测碰巧覆盖才会被发现。

---

## 背景与目标

仿照既有 `specialist_golden_eval`（黄金任务集 + 纯评分函数 + 可注入 runner）
为科研流水线建一个**确定性、离线、可 CI 化**的评测基准：

- **T1 样例集**（`backend/research_pipeline/benchmark_cases.json`）：
  四类用例，全部确定性、无网络：
  - `citation_grounding`：draft + paper_keys → 期望 unknown_keys / passed；
  - `integrity_verdict`：judge 原始输出（JSON/围栏/散文/未知值）→ 期望解析 verdict；
  - `review_binding`：稿件 + findings（含/缺证据、含未知 cite）→ 期望绑定结果与决策下限；
  - `revision_patch`：draft + patch（唯一/歧义/不存在）→ 期望应用结果。
- **T2 评分器**（`backend/research_pipeline/benchmark.py`）：
  `run_benchmark(cases=None) -> BenchmarkReport`——逐例执行并对比期望，
  产出 `{total, passed, failed, gates: {kind: {total, passed, accuracy}}, cases: [...]}`；
  复用现有纯函数（`check_citation_grounding` / `parse_verdict_detail` /
  `bind_findings + effective_severity` / `propose_patch + apply_patch`），不复制逻辑。
- **T3 CLI**：`python -m backend.research_pipeline.benchmark`
  （`--json` 输出机器可读报告；任何用例失败 → exit 1），可挂 pre-push 或 CI。
- **T4 测试**：每类 gating 的单元用例 + 整体 `run_benchmark` 全过 + 回归
  既有 research_pipeline 全套。
- **附**：`SeedLiterature` 核验（P2-1 的 literature_verify）也纳入基准
  （第五类 `seed_verification`：种子+文献池 → 期望 is_verified 与替换字段）。

### 非目标

- 真实 LLM 端到端评测（需要网络与成本；本基准只评测确定性门禁）
- 指标持久化/仪表盘（后续可接 agent_eval_runs 模式）
- 前端界面

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/research_pipeline/benchmark.py`（新） | 加载/评分/报告/CLI（`python -m`） |
| `backend/research_pipeline/benchmark_cases.json`（新） | ≥15 例带标签样例 |
| `backend/tests/unit/test_research_pipeline/test_benchmark.py`（新） | 全过断言 + 结构 + 每类回归探针 |
| `docs/technical/199-research-benchmark.md` + README | 文档 §199 |

---

## 技术方案

### 1. 用例 schema（JSON）

```json
{
  "cases": [
    {"kind": "citation_grounding", "name": "...", "draft": "...", "paper_keys": ["p1"],
     "expected": {"unknown_keys": [], "passed": true}},
    {"kind": "integrity_verdict", "name": "...", "judge_output": "{\"verdict\":\"FAIL\",...}",
     "expected": {"verdict": "FAIL"}},
    {"kind": "review_binding", "name": "...", "paper_content": "...", "paper_keys": ["p1"],
     "findings": [{"severity":"critical","detail":"...","evidence":"..."}],
     "expected": {"bound": [true], "decision": "major"}},
    {"kind": "revision_patch", "name": "...", "draft": "...",
     "old_text": "...", "new_text": "...", "expected": {"outcome": "applied", "draft_contains": "..."}},
    {"kind": "seed_verification", "name": "...", "workspace_papers": [{"paper_key":"p1","title":"..."}],
     "seeds": [{"title":"..."}], "expected": {"verified": [true]}}
  ]
}
```

### 2. 评分器

```python
def run_benchmark(cases: Optional[List[dict]] = None) -> BenchmarkReport
    # 按 kind 分派到 _eval_citation / _eval_verdict / _eval_review / _eval_patch / _eval_seed
    # 每例返回 (passed: bool, actual: dict)；异常捕获 → failed + error 字段
def format_report(report) -> str          # 终端表格
def main(argv=None) -> int               # CLI：--json / exit code
```

- 全部门禁用例期望 100% 通过（确定性 fixture）；report 记录每门禁 accuracy。
- 用例失败输出 expected vs actual 摘要，便于定位回归。

### 3. 测试

- `run_benchmark()` 全用例 passed、total ≥ 15、五类均有覆盖；
- 每类一个「探针」用例直接调用底层函数（不经过 JSON），防止 fixture 与实现脱节；
- 失败路径单测：构造一个故意错误的 case → report.failed == 1 且 error 信息包含 expected/actual。

### 4. 文档 §199

`docs/technical/199-research-benchmark.md`；README 增行，范围 15-198 → 15-199。

---

## 实施步骤

- [x] T1：benchmark.py（加载/评分/报告/CLI）+ cases JSON
- [x] T2：测试（全过 + 结构 + 探针 + 失败路径）
- [x] T3：全量验证（pytest/ruff/py38）+ 文档 §199

---

## 风险

| 风险 | 应对 |
|---|---|
| fixture 与实现双写漂移 | 评分器只调用既有纯函数；探针测试直测底层 |
| 评测指标过度拟合实现 | 用例断言的是**语义期望**（unknown_keys/verdict/decision），非实现细节 |
| py38 兼容 | 不用 3.10+ 语法；JSON 读取用 json 模块 |
| win7 同步 | research_pipeline 两端都有；无前端改动，cherry-pick 轻量 |
