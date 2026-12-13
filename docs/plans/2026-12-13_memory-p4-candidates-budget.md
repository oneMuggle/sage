# 记忆 P4：质量候选分位预算（bottom N% 清理口径）

> 在 `feat/memory-p4-candidates-budget` worktree（基于 origin/main 2026-12-13）执行；TDD，先失败测试再实现。

## 背景与目标

P0 把低质量阈值校准到 `LOW_QUALITY_THRESHOLD=0.55`（绝对分）。但绝对阈值的候选规模随库膨胀而失控：内网 860 条库中 0.39–0.62 是普通记忆的常见区间，「低于 0.55」可能标出上百条中等质量记忆，用户批量清理时容易误删；而记忆较少时又可能一个候选都没有。

诊断清单中的「相对分位阈值」落地为**预算式清理**：候选 = **库内质量分最差 N%**（与绝对阈值兜底取交集），数量受控、随库规模自适应。

**目标**
- `GET /memory/quality-candidates` 新增 `max_ratio` 参数（0 = 不限，保持旧行为）：候选按最差优先截断到 `ceil(library_size × max_ratio)` 条（至少 1）且仍需 `score < threshold`。
- 前端低质量候选模式默认 `max_ratio=0.1`（库内最差 10%），说明条/统计卡口径一致。
- 评测第 9 类新增 `candidates_budget` 用例（纯函数覆盖）。

**已验证现状**（实施无需再查）：
- 路由全库扫描（`_QUALITY_SCAN_MAX_ROWS=2000`）→ 等距采样 200 作语料 → 逐条 `score_candidate(record, scorer, threshold)` → 按 (score, created_at) 升序 → 60s 缓存（键：`threshold`）。
- 前端两处调用：候选模式 `getQualityCandidates(50, QUALITY_LOW_THRESHOLD)` 与挂载时 `getQualityCandidates(1)`（统计总数）。
- IPC 路由：`get_quality_candidates` GET `/api/v1/memory/quality-candidates?limit&threshold`。

## 技术方案

### 纯函数（`backend/memory/quality_scorer.py`，供路由与评测共用）

```python
import math

def apply_candidate_budget(
    candidates: Sequence[Dict[str, Any]],
    library_size: int,
    max_ratio: float,
) -> List[Dict[str, Any]]:
    """按"库内最差 max_ratio 比例"截断候选（调用方已按最差优先排序）。

    max_ratio <= 0 视为不限（返回全部）。预算至少 1 条（ratio>0 时），
    避免小库四舍五入后恒为 0 导致候选永远为空。
    """
    if max_ratio is None or max_ratio <= 0:
        return list(candidates)
    if library_size <= 0:
        return []
    safe_ratio = min(1.0, float(max_ratio))
    budget = max(1, int(math.ceil(library_size * safe_ratio)))
    return list(candidates[:budget])
```

### 路由（`legacy_memory_quality_routes.py`）

- 签名加 `max_ratio: float = 0.0`（夹紧 0–1）。
- 缓存键加 `max_ratio`（`cache_entry["max_ratio"] == safe_ratio`）。
- 打分收集后：`candidates = apply_candidate_budget(candidates, len(library), safe_ratio)`，再排序缓存。
- `total` 语义 = 预算截断后的候选总数（统计卡与列表一致）。
- 响应加 `"max_ratio": safe_ratio`（可观测）。

### 前端

- `memoryApi.getQualityCandidates(limit, threshold, maxRatio?)` → query 加 `max_ratio`（缺省不下发，保持旧契约）。
- `MemoryBrowser`：常量 `QUALITY_CANDIDATE_BOTTOM_RATIO = 0.1`；候选模式与挂载统计两处调用都传 0.1；说明条文案「低质量候选 · X 条（库内最差 10%，质量分 < 0.55，按最差优先）」。

### 评测（第 9 类 `memory_governance`）

- `_eval_memory_governance` 的 `op=candidates` 分支支持可选 `max_ratio` + `library_size`：打分过滤后调用 `apply_candidate_budget`。
- `benchmark_cases.json` 新增 `candidates_budget_trims_to_ratio` 用例（如 5 条全低分 + library_size 50 + ratio 0.1 → 截到 5；library_size 200 + ratio 0.01 → 2 条），expected 锁定 `candidate_ids`。

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/memory/quality_scorer.py` | +`apply_candidate_budget`（导出） |
| `backend/api/legacy_memory_quality_routes.py` | +`max_ratio` 参数/缓存键/响应字段 |
| `backend/tests/unit/test_memory_quality_scorer.py` | +预算截断单测（0/边界/小库至少 1） |
| `backend/tests/api/test_memory_quality_candidates_total.py`（或新文件） | +路由预算用例（含缓存键隔离） |
| `backend/research_pipeline/benchmark.py` | candidates op 支持 max_ratio/library_size |
| `backend/research_pipeline/benchmark_cases.json` | +用例 |
| `backend/tests/unit/test_research_pipeline/test_benchmark.py` | +probe 用例 |
| `electron/commandRoutes/memory.ts` + manifest + `commands.test.ts` | query 参数 `max_ratio` |
| `src/shared/api/memoryApi.ts` | 第三可选参数 |
| `src/widgets/memory/MemoryBrowser.tsx` | 常量 + 两处调用 + 说明条文案（注意 800 行红线，当前 ~797——若超，把文案常量放 memoryBrowserParts） |
| `src/widgets/memory/__tests__/MemoryBrowser.test.tsx` | 候选模式断言请求参数与文案 |
| `docs/technical/145-memory-quality-optimization.md` §12 + README | 归档 |
| `architecture-baseline.json` | 按实测棘轮 |

## 实施步骤

- [x] 1. 开 worktree（origin/main）并复制本计划
- [x] 2. `apply_candidate_budget` 单测先行 → 实现
- [x] 3. 路由 `max_ratio` TDD（预算截断 / ratio=0 旧行为 / 缓存键隔离）
- [x] 4. 评测第 9 类扩展 + 用例
- [x] 5. 前端 IPC / memoryApi / 候选模式 TDD
- [x] 6. 全量验证（后端目标集、py38 编译 + ruff、前端记忆目录 + Electron 契约、tsc、eslint、architecture-check；build 视负载，以 CI 为准）
- [x] 7. 文档 §12 + README + 基线
- [ ] 8. 推送 → PR（base main）→ CI → 合并 → win7 cherry-pick 同步

## 风险

- **语义边界**：`max_ratio` 是**额外收紧**（与 threshold 取交集），不会放宽候选——不低于旧行为的安全性。
- **total 口径变化**：前端统计卡「低质量」将显示预算后的条数（预期行为，文案同步说明）。
- **800 行红线**：MemoryBrowser 增加 ~6 行，若触线把 `QUALITY_CANDIDATE_BOTTOM_RATIO` 与说明条文案移入 `memoryBrowserParts`。
- **缓存**：键加 max_ratio；批量删除/反馈失效逻辑不变。
