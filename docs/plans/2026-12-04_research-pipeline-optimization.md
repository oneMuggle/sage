# 科研流水线优化：统一状态机 + 模拟审稿 + 修订教练

> 2026-12-04 · feat/research-pipeline-optimization
> 参考：[academic-research-skills](https://github.com/Imbad0202/academic-research-skills) v3.24.5（ARS）
> 前序：`2026-11-30_academic-research-optimization.md`（M1 选题对话）、`2026-12-03`（passport v2 + claim 语义分级）

---

## 背景与目标

### 现状

Sage 科研流水线各模块独立运作，缺少贯穿全链路的统一状态机：

| 模块 | 已有 | 缺失 |
|---|---|---|
| `research_ideation/` | 苏格拉底选题对话 | → 写作阶段无衔接 |
| `literature/` | 7 阶段管线 + integrity gate | → 写作/审稿无衔接 |
| `research_project/` | 6 阶段状态机（粗粒度） | 无 checkpoint 确认机制 |
| `research_writing/` | 模板化逐节写作 | 无审稿/修订环节 |
| `literature/passport.py` | 导出护照（schema v2） | 无 checkpoint 边界，不支持跨会话恢复 |

### ARS 对标

ARS 的核心创新：
1. **10 阶段流水线状态机**：每阶段结束强制用户确认，状态可持久化/恢复
2. **Integrity Gate（Stage 2.5/4.5）**：7 模式 AI 失败清单（Lu et al. 2026, Nature）
3. **两轮审稿 + 修订教练**：4-7 agent 评审面板 + 苏格拉底修订对话
4. **Material Passport 跨会话恢复**：`resume_from_passport=<hash>`

### 本 PR 目标

新增 `backend/research_pipeline/` 模块，实现：

- **T1**：统一流水线状态机（`pipeline_state_machine.py`）— 连接 ideation → literature → writing → review → revision → finalize
- **T2**：checkpoint 确认机制（`checkpoints.py`）— 每阶段结束强制用户确认，支持中期进入
- **T3**：Integrity Gate 扩展（`integrity_modes.py`）— 7 模式失败清单，用于写作完成后/修订完成后两次检查
- **T4**：模拟审稿系统（`backend/peer_review/`）— 4 agent 评审面板（methodology + domain + devil's_advocate + editorial_synthesizer）
- **T5**：修订教练（`backend/revision_coach/`）— 苏格拉底式修订对话，硬性上限 2 轮
- **T6**：测试（M1-M6）

### 非目标（后续 PR）

- 风格校准（Style Calibration）
- 跨会话 Passport 恢复（resume_from_passport）
- 协作深度观察层（Collaboration Depth Observer）
- 前端 UI 展示

---

## 涉及的文件与模块

### 新增

```
backend/research_pipeline/
    __init__.py
    models.py              # PipelineStage, PipelineState, CheckpointRecord
    pipeline_state_machine.py  # 状态转换验证 + 阶段推进
    checkpoints.py         # checkpoint 创建/确认/查询
    integrity_modes.py     # 7 模式失败清单检查器
    router.py              # FastAPI 路由

backend/peer_review/
    __init__.py
    models.py              # ReviewReport, ReviewDecision, ReviewerAgent
    reviewers.py           # 4 agent 实现（prompt-based）
    synthesizer.py         # 编辑综合决策
    router.py              # FastAPI 路由

backend/revision_coach/
    __init__.py
    models.py              # RevisionSession, RevisionRound
    coach.py               # 苏格拉底对话逻辑
    router.py              # FastAPI 路由

backend/tests/unit/test_research_pipeline/
    test_state_machine.py
    test_checkpoints.py
    test_integrity_modes.py
    test_peer_review.py
    test_revision_coach.py
```

### 修改

- `backend/main.py`：注册新路由
- `backend/literature/integrity.py`：注释说明与 `integrity_modes.py` 的关系

---

## 技术方案

### T1：流水线状态机

```python
class PipelineStage(str, Enum):
    IDEATION = "ideation"           # 选题对话
    LITERATURE = "literature"       # 文献调研
    PLANNING = "planning"           # 研究计划
    WRITING = "writing"             # 论文写作
    PRE_INTEGRITY = "pre_integrity" # Stage 2.5 完整性检查
    REVIEW = "review"               # 模拟审稿
    REVISION = "revision"           # 修订（含教练对话）
    POST_INTEGRITY = "post_integrity" # Stage 4.5 终稿完整性检查
    FINALIZE = "finalize"           # 导出

# 合法转换：顺序前进一格，允许 REVISION → REVIEW（重审，最多 1 次）
VALID_TRANSITIONS = {
    IDEATION: {LITERATURE},
    LITERATURE: {PLANNING},
    PLANNING: {WRITING},
    WRITING: {PRE_INTEGRITY},
    PRE_INTEGRITY: {REVIEW, WRITING},  # FAIL → 回退写作
    REVIEW: {REVISION, FINALIZE},       # Accept → 终稿；Minor/Major → 修订
    REVISION: {POST_INTEGRITY, REVIEW}, # 修订后 → 重审（最多 1 次）
    POST_INTEGRITY: {FINALIZE, REVISION}, # FAIL → 回退修订
    FINALIZE: set(),
}
```

### T2：checkpoint 确认机制

```python
@dataclass(frozen=True)
class CheckpointRecord:
    id: str                  # "{project_id}:{stage}:{timestamp}"
    project_id: str
    stage: PipelineStage
    status: CheckpointStatus # PENDING / CONFIRMED / SKIPPED
    created_at: datetime
    confirmed_at: Optional[datetime]
    user_decision: Optional[str]  # 用户选择（如 Accept/Minor/Major/Reject）
```

每阶段结束创建 PENDING checkpoint，用户确认后改为 CONFIRMED，方可推进。

### T3：Integrity Gate 7 模式

```python
FAILURE_MODES = {
    "M1": "implementation_bug",      # 实现 bug 通过自审
    "M2": "hallucinated_citation",   # 引用幻觉
    "M3": "hallucinated_result",     # 结果幻觉
    "M4": "shortcut_reliance",       # 捷径依赖
    "M5": "bug_as_insight",          # bug 包装为洞察
    "M6": "methodology_fabrication", # 方法论捏造
    "M7": "frame_lock",              # 框架锁定
}
```

检查器对每个模式生成 prompt，由 LLM 判定 PASS/FAIL/SUSPECTED。

### T4：模拟审稿 4 agent

| Agent | 职责 | 输出 |
|---|---|---|
| `methodology_reviewer` | 方法论合理性 | 方法缺陷列表 + 严重度 |
| `domain_reviewer` | 领域知识正确性 | 事实错误列表 + 修正建议 |
| `devils_advocate` | 反驳测试（对抗性） | 最强反驳论点 + 反驳强度 1-5 |
| `editorial_synthesizer` | 综合决策 | Accept / Minor / Major / Reject + 修订路线图 |

### T5：修订教练

- 苏格拉底式对话：不直接改，引导用户决策
- 硬性上限：最多 2 轮修订（1 轮初修 + 1 轮重审修订）
- 每轮结束生成 delta 报告（变更摘要）

---

## 实施步骤

- [x] T1：`research_pipeline/models.py` + `pipeline_state_machine.py`
- [x] T2：`research_pipeline/checkpoints.py`
- [x] T3：`research_pipeline/integrity_modes.py`
- [x] T4：`peer_review/` 四模块（models + reviewers + synthesizer + router）
- [x] T5：`revision_coach/` 三模块（models + coach + router）
- [x] T6：单元测试（M1-M6）
- [x] M7：注册路由到 `backend/main.py`
- [x] M8：更新架构棘轮 baseline

---

## 风险评估

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| 状态机与现有 `research_project/state_machine.py` 语义冲突 | 中 | 高 | 新模块独立，不修改现有状态机；通过 router 桥接 |
| 7 模式检查器 prompt 过长导致 LLM 超时 | 低 | 中 | 每模式单独调用，设 timeout=60s |
| 审稿 agent 输出格式不一致 | 中 | 中 | 用 frozen dataclass 强约束输出结构 |
| py38 兼容性（win7 分支） | 高 | 低 | 全程 `Optional` / `Tuple` / `Dict`，不写 PEP 585/604 |

---

## 依赖

- 现有 `literature/integrity.py`（不修改，`integrity_modes.py` 独立存在）
- 现有 `research_project/models.py`（不修改，通过 `project_id` 关联）
- 现有 `research_writing/`（不修改，`WRITING` 阶段调用其 API）

---

## 实施后记录（2026-12-04）

- **真实 bug 修复**：`backend/peer_review/reviewers.py:_severity_from` 原先比较 `severity.value`（小写）与 `raw.upper()` → 永远 COMMENT，使 `derive_decision` 的 CRITICAL→REJECT 路径失效。改为比较 `severity.name`（大写）。
- **异步 seam 统一**：`integrity_modes.check_single_mode` / `run_all_modes` 由同步 `Callable[[str], str]` 改为异步 `LLMCallable`，与 `peer_review` / `revision_coach` 共用 `research_pipeline/models.py` 中定义的单一 seam。`run_all_modes` 使用 `asyncio.gather` 并行 7 模式判定。
- **优雅降级**：LLM 判定失败时 `check_single_mode` 返回 `SUSPECTED`（带 reasoning），不中断整个 7 模式报告。
- **ruff I001 / SIM108 / F401 / PT011** 全部已清理。
- **测试 83 个** 全部通过；`test_router_registration.py` 通过；`architecture-check.mjs` 通过（`backend/main.py` baseline 1968 → 1997）。
