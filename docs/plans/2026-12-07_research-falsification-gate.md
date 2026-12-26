# 科研流水线 P2-3：可证伪性与选题质量门禁

> 2026-12-07 · feat/research-falsification-gate
> 前序：P0-1 §190、P0-2 §191、P0-3 §192、P0-4 §193、P1-1 §194、P1-2 §195、
> P1-3 §197、P2-1 §198、P2-2 §199（评测基准）
> 调研来源：`/home/fz/project/academic` 对标调研 **原编号 P2-2**
> （ResearchStudio IdeaSpark 的 `falsification_structure_check` + `naive_baseline`
> + `idea_quality` 三轴评分；academic-research-skills 的执行型门思路）。
>
> **编号说明**：本里程碑沿用 sage 侧 P 系列（P2-1 选题真实文献、P2-2 评测基准），
> 对应调研原文的 P2-2「可证伪性与选题质量评测」。调研原文的 P3-1（评测基准）
> 即本系列的 P2-2；调研原文的 P2-3（文献与写作质量纪律）留作后续 P2-4。

---

## 背景与目标

调研结论：sage 的科研流水线在 **门禁的"语义"** 上仍有洞——

1. **没有可证伪性门**：RQ Brief 只问"研究什么"，不问"怎样才算被推翻"，
   于是选题天然不可证伪（Popper 意义上的空转）。
2. **没有 naive baseline 纪律**：LLM 生成的方案从未被迫回答"最朴素的版本是什么、
   为什么它已经不行"，导致"为什么不用现成基线"这个问题被系统性跳过。
3. **没有 idea_quality 评分**：选题质量无客观刻度，人工评审也无证据可依。

调研原文给出的两个执行型门：

- `falsification_structure_check`：最小实验 + 指标方向 + **具名 load-bearing 变量**
  + **非重言式负控**；**只有 `executed: true` 的 fail 才阻塞**（未执行的预测只提示）。
- `idea_quality`：3 轴 A/B/C 评分，**每分必须引用原文证据**，A≤2 或 C≤2 封顶
  borderline；成对盲评优先于绝对分。

### 目标

在 `research_ideation` 内新增**纯函数确定性门禁**（不调 LLM，与 P1-1 诚信门禁 /
P1-2 证据绑定 / P2-1 种子核验 / P2-2 评测基准同一风格）：

- **T1** 模型扩展：`FalsificationPrediction` / `NaiveBaseline` / `IdeaQualityAxis` /
  `IdeaQuality`，`RQBrief` 追加三个字段。
- **T2** `backend/research_ideation/quality_gate.py`：纯函数判定
  （结构检查 + 重言式负控检测 + 证伪判定 + 三轴评分接地 + borderline 封顶）。
- **T3** 接线：`finalize` prompt 要求 LLM 产出三块内容 → 解析 → 随 brief 落库；
  质量报告为**纯函数派生**、由 router **读时重算**（不新增端点、不落库）。
- **T4** 前端：Brief 面板新增「选题质量门禁」卡片（可证伪性预测 / naive baseline /
  三轴评分与证据），**阻塞性问题时禁用阶段推进按钮**（StageGateBar 已有
  `disabledReason` 能力）。
- **T5** 评测基准扩容：新增第 6 类门禁 `falsification`（延续 P2-2 的回归棘轮）。

### 非目标

- 不做真实实验执行（`executed` 由上游/人工回填）。
- 不做 LLM 评分（评分与证据由 LLM 产出、**由确定性脚本判定接地与封顶**）。
- 不改流水线 checkpoint 语义（阶段推进的硬门禁只在前端禁用 + 后端 preflight 暴露）。

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/research_ideation/models.py` | 新增 4 个 frozen dataclass + `RQBrief` 追加 3 字段 |
| `backend/research_ideation/quality_gate.py`（新） | 纯函数门禁判定 |
| `backend/research_ideation/agent.py` | finalize prompt 扩展 + 解析 + 门禁结果挂载 |
| `backend/research_ideation/store.py` | 新字段持久化 + **修复 `is_verified` 未持久化** |
| `backend/research_ideation/router.py` | DTO 扩展 + **读时重算**质量报告（`RQBriefDTO.quality_report`） |
| `backend/research_pipeline/benchmark.py` + `benchmark_cases.json` | 第 6 类门禁 `falsification` |
| `backend/tests/research_ideation/test_quality_gate.py`（新） | 门禁单测 |
| `backend/tests/research_ideation/test_agent.py` | 三块解析 + 容错 |
| `backend/tests/research_ideation/test_store.py` | 序列化往返 + 旧数据兼容 |
| `backend/tests/research_ideation/test_router.py` | DTO 报告 + 阻塞判定 |
| `backend/tests/unit/test_research_pipeline/test_benchmark.py` | 第 6 类探针 |
| `src/features/research-ideation/types.ts` | 新类型 |
| `src/features/research-workspace/stages/IdeationStage.tsx` | 门禁卡片 + 推进禁用 |
| `src/features/research-workspace/__tests__/IdeationStage.test.tsx` | 前端用例 |
<<<<<<< HEAD
| `docs/technical/204-research-falsification-gate.md` + README | 文档 §204 |
=======
| `docs/technical/200-research-falsification-gate.md` + README | 文档 §200 |
>>>>>>> origin/main

---

## 技术方案

### 1. 模型（`models.py`）

```python
@dataclass(frozen=True)
class FalsificationPrediction:
    minimal_experiment: str      # 最小实验（能推翻结论的最小设置）
    metric: str                 # 观测指标
    expected_direction: str      # "increase" | "decrease" | "no_change"
    load_bearing_variable: str   # 具名 load-bearing 变量（不得为泛称）
    negative_control: str        # 负控（不得重言式）
    executed: bool = False       # 该预测是否已执行
    observed_direction: str = ""  # 实测方向（executed 时必填）
    observed_note: str = ""      # 实测摘要（仅供人读）

@dataclass(frozen=True)
class NaiveBaseline:
    naive_approach: str          # 最朴素的实现
    why_insufficient: str        # 为什么它已经不行

@dataclass(frozen=True)
class IdeaQualityAxis:
    axis: str                   # "A" 重要性/新颖性 | "B" 可行性 | "C" 可检验性
    score: int                  # 1..5
    evidence: tuple[str, ...]   # 逐字原文证据片段
    rationale: str = ""

@dataclass(frozen=True)
class IdeaQuality:
    axes: tuple[IdeaQualityAxis, ...]
    pairwise_wins: int = 0      # 成对盲评（优先于绝对分）
    pairwise_losses: int = 0
```

`RQBrief` 追加（带默认值，旧数据兼容）：

```python
    falsification_predictions: tuple[FalsificationPrediction, ...] = ()
    naive_baseline: Optional[NaiveBaseline] = None
    idea_quality: Optional[IdeaQuality] = None
```

### 2. 门禁判定（`quality_gate.py`，纯函数）

```python
DIRECTIONS = ("increase", "decrease", "no_change")
_GENERIC_LOAD_BEARING = {"方法", "模型", "参数", "算法", "系统", "技术", "配置",
                          "method", "model", "parameter", "algorithm", "system"}
_REMOVAL_VERBS = ("去掉", "移除", "置零", "设为 0", "设为0", "关闭", "不启用",
                  "remove", "disable", "set to zero", "turn off")

def falsification_structure_check(p: FalsificationPrediction) -> tuple[GateIssue, ...]:
    """结构检查 + 重言式负控检测；executed 的预测另有证伪判定。"""
```

规则（issue 带 `blocking` 标记）：

| code | 触发 | blocking |
|---|---|---|
| `missing_experiment` | `minimal_experiment` 为空 | 否 |
| `missing_metric` | `metric` 为空 | 否 |
| `invalid_direction` | `expected_direction` 不在 `DIRECTIONS` | 否 |
| `unnamed_load_bearing` | 变量为空或为泛称 | 否 |
| `missing_control` | `negative_control` 为空 | 否 |
| `tautological_control` | 负控提到被干预变量本身且含"移除/置零"类动词 | 否 |
| `missing_observation` | `executed=True` 但 `observed_direction` 为空 | **是** |
| `falsified` | `executed=True` 且实测方向与预期方向不一致 | **是** |

> 与调研一致：**只有 `executed=True` 的失败才阻塞**；结构问题只提示不阻塞。

```python
def check_falsification(brief) -> FalsificationCheck   # 汇总；无预测 → advisory issue
def check_naive_baseline(brief) -> tuple[GateIssue, ...]
def check_idea_quality(brief, source_text) -> IdeaQualityCheck
```

`check_idea_quality` 判定：

- 三轴齐全（A/B/C 各一），缺轴 → issue；
- 分数 ∈ 1..5，否则 issue；
- 每轴 **必须有证据**（`evidence` 非空）→ 否则 issue `axis_without_evidence`；
- 证据必须**逐字命中** `source_text`（RQ Brief 的研究问题/假设/概念/方法提示
  + 对话原文拼接），否则 issue `evidence_not_grounded`；
- verdict：`A ≤ 2 或 C ≤ 2` → `borderline`（封顶）；否则均分 ≥ 4 → `strong`；
  其余 `normal`；缺轴 → `unrated`。

`source_text` 由调用方拼装（agent 用 brief + turns），保证判定纯函数、无副作用。

### 3. 接线

- `_FINALIZE_PROMPT` 追加三块输出 schema（含 `executed`/`observed_direction` 说明）。
- `agent._generate_brief()` 解析三块 → 构造模型 → `replace(brief, ...)`。
- **质量报告不落库**：它是 brief + turns 的**纯函数派生**，由
  `router._brief_to_dto()` 在读时调用 `evaluate_brief_quality()` 重算，
  塞进 `RQBriefDTO.quality_report`。
  （原计划的 `GET /{id}/quality-check` 复核端点因此**不需要新增**——
  判定逻辑改动即时生效，Electron 侧路径型透传，IPC manifest 不变。）
- `store._serialize_brief` 写入新字段并**补上 `is_verified`/`verified_paper_key`/
  `verified_url`**（P2-1 遗漏，回读会丢核验标记）。

### 4. 前端

- `types.ts`：`FalsificationPrediction` / `NaiveBaseline` / `IdeaQualityAxis` /
  `IdeaQuality` / `GateIssue` / `AxisScore` / `QualityReport`；`RQBrief` 追加
  四个**可选**字段（旧数据兼容）。
- `IdeationStage.tsx`：`BriefReadyView` 末尾渲染「选题质量门禁」卡片——
  总体结论徽标（通过/有改进建议/存疑/未通过）+ 阻塞问题 + 改进建议 +
  可证伪性预测 + naive baseline + 三轴评分与证据 + 成对盲评；
  `blocking` 时把 `选题质量门禁未通过：<首条问题>` 传给
  `<StageGateBar disabledReason={...} />`（该 prop 已具备禁用能力）。

### 5. 评测基准扩容

`benchmark.py` 的 `GATE_KINDS` 增 `"falsification"`，
`_eval_falsification` 调用 `check_falsification`，
`benchmark_cases.json` 增 7 例（结构齐全 / 缺实验 / 重言式负控 / 泛称承重变量 /
已证伪阻塞 / 已执行缺观测阻塞 / 无预测）。

---

## 实施步骤

- [x] T1：models 扩展 + quality_gate 纯函数
- [x] T2：单测（门禁全规则 + 边界）
- [x] T3：agent/router/store 接线（含 is_verified 持久化修复）
- [x] T4：前端类型 + 门禁卡片 + 推进禁用
- [x] T5：评测基准第 6 类门禁
<<<<<<< HEAD
- [x] T6：全量验证（pytest/ruff/py38/前端）+ 文档 §204
=======
- [x] T6：全量验证（pytest/ruff/py38/前端）+ 文档 §200
>>>>>>> origin/main

---

## 风险

| 风险 | 应对 |
|---|---|
| LLM 不按 schema 产出三块内容 | 解析容错（缺字段→空），门禁如实报"缺可证伪性预测"，不硬失败 |
| 证据接地误伤（brief 文本被改写） | 接地用逐字命中 + 空白归一（对齐 §194 引用接地的做法） |
| 门禁噪声淹没真正阻塞项 | blocking 只给 `executed` 的失败；结构问题仅提示 |
| 旧 session 回读 | 新字段全部带默认值；序列化用 `.get()` 兼容旧 JSON |
| win7 同步 | 后端纯 Python + 前端 TS，无 3.10+ 语法；cherry-pick 轻量 |
