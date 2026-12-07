# 科研流水线评测基准：质量门禁带标签样例集（P2-2）

> 2026-12-07 新增。P0–P2 建立了五类确定性质量门禁（引用接地 / 诚信判定 /
> 审稿证据绑定 / 修订补丁 / 种子文献核验），但此前只有零散单测——
> 门禁语义回归只能靠某个特定单测碰巧覆盖。本基准为它们提供**带标签样例集 +
> 可度量的评分**，形成 CI 回归棘轮。
> 计划：`docs/plans/2026-12-07_research-benchmark.md`（已完成）。

## 一、用例集（`backend/research_pipeline/benchmark_cases.json`）

17 例、五类，全部确定性无网络：

| kind | 覆盖 | 断言 |
|---|---|---|
| `citation_grounding` | 全部已知 key / 未知 key / 无引用 | unknown_keys、passed |
| `integrity_verdict` | 严格 JSON / 代码围栏 / 散文 / 未知 verdict | 解析出的 verdict |
| `review_binding` | 已绑定 CRITICAL / 未绑定降级 / 未知 cite / 无意见 | bound 标志、决策下限 |
| `revision_patch` | 唯一命中应用 / 歧义拒绝 / 不存在拒绝 | outcome、替换后文本 |
| `seed_verification` | 精确命中 / 无命中 / CJK 包含匹配 | is_verified |

## 二、评分器（`backend/research_pipeline/benchmark.py`）

- `run_benchmark(cases=None) -> BenchmarkReport`：逐例分派到五类评估器，
  **只调用各模块既有纯函数**（`check_citation_grounding` /
  `parse_verdict_detail` / `bind_findings + derive_decision` /
  `propose_patch + apply_patch` / `verify_seeds`），不复制逻辑。
- 报告：`{total, passed, failed, gates: {kind: {total, passed, accuracy}}, cases}`；
  单例异常不中断基准（记 error 字段）。
- 断言对象是**语义期望**（值/决策/结果），不是实现细节。

## 三、CLI

```bash
python -m backend.research_pipeline.benchmark          # 终端计分卡
python -m backend.research_pipeline.benchmark --json   # 机器可读
```

任何用例失败 → 退出码 1（可挂 CI / pre-push）。

## 四、测试

- `test_benchmark.py`（11 例）：全用例通过（五门禁 accuracy=1.0）、
  用例 schema、五类「探针」（直测底层函数防 fixture 漂移）、
  失败用例报告（[FAIL] 明细含 expected/actual）、未知类别、CLI JSON 成功与失败退出码。

## 五、相关文档

- [§194 诚信门禁结构化](./194-integrity-grounding.md)
- [§195 模拟审稿并行互盲 + 证据绑定](./195-peer-review-blind-evidence.md)
- [§197 修订 patch 闭环](./197-revision-patch-loop.md)
- [§198 选题真实文献](./198-ideation-real-literature.md)
