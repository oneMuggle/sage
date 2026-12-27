# 可证伪性与选题质量门禁（P2-3）

> 2026-12-07 新增。P0–P2 已建立五类确定性质量门禁（引用接地 / 诚信判定 /
> 审稿证据绑定 / 修订补丁 / 种子文献核验），但**选题阶段本身没有门禁**——
> RQ Brief 只回答"研究什么"，从不回答"怎样才算被推翻"，于是选题天然不可证伪；
> LLM 生成的方案也从未被迫回答"最朴素的版本是什么、为什么它已经不行"。
>
> 本里程碑把调研原文（`/home/fz/project/academic` 对标 ResearchStudio IdeaSpark）
> 的两个执行型门落到 sage：**可证伪性结构检查** + **选题质量三轴评分**，
> 全部为**纯函数、不调 LLM**，并接入评测基准形成回归棘轮。
> 计划：`docs/plans/2026-12-07_research-falsification-gate.md`（已完成）。

## 一、模型（`backend/research_ideation/models.py`）

四个 frozen dataclass，`RQBrief` 追加三个带默认值的字段（旧会话回读兼容）：

| 类型 | 字段 | 语义 |
|---|---|---|
| `FalsificationPrediction` | `minimal_experiment` / `metric` / `expected_direction` / `load_bearing_variable` / `negative_control` / `executed` / `observed_direction` / `observed_note` | 一条"怎样才算被推翻"的预测 |
| `NaiveBaseline` | `naive_approach` / `why_insufficient` | 最朴素的版本 + 为什么它已经不行 |
| `IdeaQualityAxis` | `axis`（A/B/C）/ `score`（1–5）/ `evidence`（原文逐字片段）/ `rationale` | 单轴评分 |
| `IdeaQuality` | `axes` / `pairwise_wins` / `pairwise_losses` | 三轴汇总 + 成对盲评战绩 |

`RQBrief` 新增：`falsification_predictions`（默认 `()`）、
`naive_baseline`（默认 `None`）、`idea_quality`（默认 `None`）。

## 二、门禁判定（`backend/research_ideation/quality_gate.py`）

纯函数模块。**LLM 只负责产出候选内容，判定一律由确定性脚本做**——
与 §194 引用接地、§195 证据绑定、§198 种子核验同一风格。

### 2.1 可证伪性结构检查

| code | 触发 | blocking |
|---|---|---|
| `missing_experiment` | `minimal_experiment` 为空 | 否 |
| `missing_metric` | `metric` 为空 | 否 |
| `invalid_direction` | `expected_direction` 不在 `increase/decrease/no_change` | 否 |
| `unnamed_load_bearing` | 承重变量为空 / 泛称（"模型""方法""参数"…）/ 单字占位 | 否 |
| `missing_control` | `negative_control` 为空 | 否 |
| `tautological_control` | 负控提到的正是承重变量本身，且含"去掉/移除/置零/关闭"类动词 | 否 |
| `missing_observation` | `executed=True` 但 `observed_direction` 为空 | **是** |
| `falsified` | `executed=True` 且实测方向与预期方向不一致 | **是** |
| `no_falsification_prediction` | 整份 brief 没有任何预测 | 否 |

> **阻塞策略**：与对标调研一致——**只有 `executed=True` 的失败才阻塞**。
> 结构问题（缺字段、负控重言式）只作提示，避免 LLM 输出格式抖动把整条流水线卡死。
> 方向比对前会做**近义词归一**（"下降"/"decrease"/"lower" → `decrease`）。

### 2.2 naive baseline 审计

`missing_naive_baseline` / `missing_naive_approach` / `missing_naive_rationale`，
全部为提示级（不阻塞）。

### 2.3 三轴评分接地与封顶

- 轴必须齐全（A/B/C），缺轴 → `missing_axis`，结论 `unrated`；
- 分数须 ∈ 1–5，否则 `invalid_score`；
- 每轴**必须有证据**，否则 `axis_without_evidence`；
- 证据必须**逐字命中**"原文"（空白折叠后比较），否则 `evidence_not_grounded`；
- 结论：`A ≤ 2` 或 `C ≤ 2` → `borderline`（**封顶**）；三轴均 ≥ 4 → `strong`；
  其余 `normal`。成对盲评（`pairwise_wins/losses`）作为参考展示，**优先于绝对分**。

"原文"由 `build_source_text(brief, turns)` 拼装：研究问题 + 假设 + 核心概念 +
方法提示 + 对话内容。

### 2.4 总报告

`evaluate_brief_quality(brief, source_text) -> QualityReport`：

- `verdict`：`blocked` → `borderline` / `unrated` → `advisory`（有提示但无阻塞）→ `pass`；
- `blocking`：仅当存在阻塞级 issue；
- `issues`：三块问题的合集（每条带 `code` / `message` / `blocking` / `subject`）。

## 三、接线

- **agent**（`backend/research_ideation/agent.py`）：`_FINALIZE_PROMPT` 追加
  `falsification_predictions` / `naive_baseline` / `idea_quality` 三块 schema；
  解析函数 `_parse_predictions` / `_parse_naive_baseline` / `_parse_idea_quality`
  全部**容错**（非列表/非字典元素跳过、字符串布尔还原、非数字分数回落）——
  LLM 格式抖动不会让 finalize 崩，门禁会如实报"缺可证伪性预测"。
- **store**（`backend/research_ideation/store.py`）：序列化新字段；同时
  **修复 P2-1 遗漏**——`is_verified` / `verified_paper_key` / `verified_url`
  此前未落库，回读会丢核验标记。
- **router**（`backend/research_ideation/router.py`）：DTO 扩展
  （`FalsificationPredictionDTO` / `NaiveBaselineDTO` / `IdeaQualityDTO` /
  `GateIssueDTO` / `AxisScoreDTO` / `QualityReportDTO`）；
  **质量报告不落库**——它是 brief + turns 的**纯函数派生**，读时由
  `_brief_to_dto` 重算塞进 `RQBriefDTO.quality_report`。这样判定逻辑改动即时生效，
  且不需要新增端点（Electron 侧是路径型透传，IPC manifest 不变）。

## 四、前端

- `src/features/research-ideation/types.ts`：`FalsificationPrediction` /
  `NaiveBaseline` / `IdeaQualityAxis` / `IdeaQuality` / `GateIssue` /
  `AxisScore` / `QualityReport`，并扩展 `RQBrief`（四个**可选**字段，旧数据兼容）。
- `src/features/research-workspace/stages/IdeationStage.tsx`：
  `BriefReadyView` 末尾新增「选题质量门禁」卡片——结论徽标
  （通过 / 有改进建议 / 存疑 / 未通过）+ 阻塞问题 + 改进建议 +
  可证伪性预测（含预期/实测方向） + Naive Baseline + 三轴评分与证据 + 成对盲评。
  **存在阻塞级问题时禁用阶段推进**：把 `选题质量门禁未通过：<首条问题>`
  传给 `StageGateBar` 的 `disabledReason`（该 prop 已具备 `blocked` 能力）。

## 五、评测基准扩容（P2-2 棘轮延续）

- `GATE_KINDS` 增第 6 类 `"falsification"`，评分器 `_eval_falsification`
  **只调用** `check_falsification`（不复制逻辑）；
- `benchmark_cases.json` 增 7 例：结构齐全 / 缺最小实验 / 重言式负控 /
  泛称承重变量 / 已证伪（阻塞）/ 已执行缺观测（阻塞）/ 无预测；
- `test_benchmark.py` 增"探针"直测 `check_falsification`，防止 fixture 与实现脱节；
- `test_benchmark_all_cases_pass` 断言 `set(gates.keys()) == set(GATE_KINDS)`，
  新增门禁类别**必须**同时加用例。

## 六、测试

| 文件 | 用例 |
|---|---|
| `backend/tests/research_ideation/test_quality_gate.py` | 39 例：结构全规则、重言式负控（中/英）、方向近义词归一、观测阻塞、三轴接地、borderline 封顶、总报告 |
| `backend/tests/research_ideation/test_agent.py` | 4 例：三块解析 / 缺块容错 / 畸形容错 / 字符串布尔与非数字分数 |
| `backend/tests/research_ideation/test_store.py` | 5 例：种子核验字段 + 三块新字段往返、旧数据兼容 |
| `backend/tests/research_ideation/test_router.py` | 4 例：报告随 DTO 返回、证伪阻塞、提示级、证据对照 turns 接地 |
| `backend/tests/unit/test_research_pipeline/test_benchmark.py` | 第 6 类门禁探针 |
| `src/features/research-workspace/__tests__/IdeationStage.test.tsx` | 3 例：徽标与三块内容渲染、阻塞级禁用推进、提示级不阻塞 |

## 七、相关文档

- [§194 诚信门禁结构化](./194-integrity-grounding.md)
- [§195 模拟审稿并行互盲 + 证据绑定](./195-peer-review-blind-evidence.md)
- [§198 选题真实文献](./198-ideation-real-literature.md)
- [§199 科研流水线评测基准](./199-research-benchmark.md)
