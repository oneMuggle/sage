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

## 五、第 10 类 reviewer_calibration（2026-12-17）

在既有 9 类（累计 45 例）基础上新增 `reviewer_calibration` 门禁类别（4 例，总计
**10 类 49 例**），复用审稿校准纯函数（`backend/peer_review/calibration.py`，
见 §200 §八）：用例给合成 `pairs: [{expected, predicted}]`，评估器调用
`compute_decision_error_profile`，断言 `fnr / fpr / balanced_accuracy / passed /
missing_sides / minor_major_boundary` 等语义期望。

- `calibration_perfect_agreement`：四标签全一致 → fnr 0 / fpr 0 / balanced 1.0 / passed。
- `calibration_over_harsh_fails_threshold`：可接受侧被判大修 → fnr 0.5 → passed=false。
- `calibration_missing_reject_side_not_computable`：缺拒稿侧 → fpr/balanced/passed 为 null，
  `missing_sides=["reject"]`，边界表 null。
- `calibration_minor_major_boundary_counts`：Minor/Major 边界 2×2 计数（fnr 0.3333 / fpr 0.5）。
- `_check_expected` 对该类做白名单键逐一比对（未知期望键 / 空期望 → 失败，防拼写静默通过）。

## 六、相关文档

- [§198 诚信门禁结构化](./198-integrity-grounding.md)
- [§200 模拟审稿并行互盲 + 证据绑定](./200-peer-review-blind-evidence.md)
- [§201 修订 patch 闭环](./201-revision-patch-loop.md)
- [§202 选题真实文献](./202-ideation-real-literature.md)

## 七、M1 批次扩容：14 类 79 例（2026-12-20，win7 同步）

- 新增 4 类（评估器拆到 `backend/research_pipeline/benchmark_ext.py`，主文件守 800 行棘轮）：
  `integrity_gate`（6 例，完整性门控阻塞/override/零容忍）、`revision_drift`（7 例，
  强度梯子含 plain↔proves 转换 / token 守恒与 token_pending / 处置）、`claim_audit`
  （6 例，分级/未引断言含 CJK-英文混写 / 分层采样）、`novelty_check`（7 例，
  overlap 含短词边界 / level / 词项解析 / 双通道窗含空通道回退）；win7 总计 14 类 79 例
  （memory_governance 较 main 多 4 例）全绿。

## 八、M2 批次扩容：18 类 95 例（2026-12-21，win7 同步）

- 新增 4 类：`citation_verification`（6 例：标题相似度 / 字段比对 / DOI 门三值
  lookup_verified）、`prisma_dual`（4 例：双筛合并 / 信度三报 / QC 抽样 / near-miss）、
  `ideation_contract`（4 例：瓶颈陈述 / 用户方向 / 方法谱系）、`citation_format`
  （2 例：GB/T 7714 参考文献 + LaTeX bundle）。期望键白名单 `EXT_EXPECTED_KEYS`
  收在 `benchmark_ext.py`；总计 18 类 95 例全绿（win7 与 main 一致）。

## 九、M3 批次扩容：27 类 140 例（2026-12-22，win7 同步）

- 新增 9 类（评估器拆到 `benchmark_ext_m3.py`，`benchmark_ext.py` 保留 M2 评估器 +
  `EXT_EXPECTED_KEYS` 白名单）：
  - `literature_kernel`（7 例：run.lock 忙拒 / 过期接管 + 失效传播 input/output/delete 三态 + 干净推进 + request_superseded）；
  - `literature_auto`（5 例：fake LLM search 步 / 坏 JSON / request_id 不符 / user_step 不代答 / command 自动跑）；
  - `source_pool`（5 例：三池适配合并去重 / 阶段桥接对齐与错配 / 规划大纲 hint）；
  - `measurement`（5 例：测量信封合法 / NOT_RUN 一等公民 / 单家族无效 / 篡改 agreement 捕获 / 空结果降级）；
  - `citation_metrics`（4 例：全对 / 部分 + P0 漏引 / 正文提取 / 空引用）；
  - `sxs_eval`（4 例：解析 / 一致左胜 / 位置偏置 / 运行期恒 A）；
  - `perspective_queries`（4 例：persona 解析 / 历史压缩旧问答 / 词数截断 / 未用证据打分）；
  - `figure_trace`（6 例：解析 / 缺 key block / 含糊 transformation / 空 limitations advisory / 双向核对正反）；
  - `presentation_qa`（5 例：五档分类 + 文本框估算 sparse/overflow）。
  总计 **27 类 140 例**全绿（win7 与 main 一致）；`benchmark.py` 744 行内。

## 十、M4 批次扩容：28 类 163 例（2026-12-22，win7 同步）

- 新增 1 类 `patent_line`（23 例，评估器拆到 `benchmark_ext_m4.py`，按 `op` 分派：
  route 7 / merge_rounds 1 / pool 1 / d1 2 / gate 4 / features 2 / disclosure 2 /
  chart 2 / revision 2）：子技能路由与须点名门控、查新两轮去重合并、无摘要精排封顶、
  D1 日期门与未钉住、三态门禁与降级、逐特征表 F 号口径、交底书自检、对照表空证据降强、
  修订记录 append-only。期望键白名单 `EXT_EXPECTED_KEYS["patent_line"]`；
  总计 **28 类 163 例**全绿（win7 与 main 一致）。
