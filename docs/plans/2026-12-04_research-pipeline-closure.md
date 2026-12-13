# 科研流水线推进闭环（P0-1）：状态持久化 + 显式 checkpoint 确认

> 2026-12-04 · feat/research-pipeline-closure
> 参考：`academic-research-skills`（FULL/SLIM/MANDATORY checkpoint + Run Ledger）、
> `ResearchStudio-Idea`（磁盘状态 + 只读 next 导航器）
> 前序：`2026-12-04_research-pipeline-optimization.md`（9 阶段状态机骨架）、
> `2026-12-04_research-workspace-ui.md`（9 阶段前端工作区）

---

## 背景与目标

### 现状问题（调研结论）

1. `research_pipeline` 状态只存进程内存（`router.py:StateStore`），重启即丢。
2. `advance_pipeline()` 在推进时**自动确认**当前 checkpoint（`checkpoints.py:112-113`），
   `confirm_checkpoint` / `skip_checkpoint` 只被测试使用，没有 HTTP 端点 ——
   所谓"每阶段人工确认"名存实亡。
3. 前端只有完整性/审稿/修订三个阶段调用 `advanceStage`，前 4 个阶段
   （IDEATION / LITERATURE / PLANNING / WRITING）没有任何推进按钮，
   新项目在 UI 内无法端到端推进。

### 本 PR 目标

把 9 阶段流水线从"内存状态外壳"升级为**可持久化、显式确认、可在 UI 内端到端推进**的闭环：

- **T1**：Pipeline 状态与 checkpoint 落 SQLite（沿用 `research_ideation/store.py` 的
  `_SQLITE_LOCK` + `ensure_schema` + 事务模式）。
- **T2**：checkpoint 语义重构 —— 推进前必须已确认/跳过；新增 confirm/skip 状态级函数；
  MANDATORY 阶段（PRE_INTEGRITY / REVIEW / POST_INTEGRITY）不可跳过；跳过必须写理由。
- **T3**：新增 `POST /{id}/checkpoints/{cp_id}/confirm|skip` 端点；`/init` 幂等。
- **T4**：前端 API/IPC 接线 + `StageGateBar` 底栏（确认/跳过/推进），
  接入全部 9 个阶段（前 4 阶段补上推进入口）。
- **T5**：后端单测（store 持久化、checkpoint 语义、router 全链路）+ 前端 store 测试。
- **T6**：文档更新 + 清理 `App.tsx` 重复路由。

### 非目标（后续 PR，见文末"后续里程碑"）

- literature 内核 HTTP API 与 UI 文献阶段接管（P0-2）
- 阶段产物链/护照贯穿（P0-3）
- 分节写作与引用强制（P0-4）

---

## 涉及的文件与模块

### 后端

```
backend/research_pipeline/models.py          # CheckpointRecord 增加 note 字段
backend/research_pipeline/checkpoints.py     # 新增 confirm/skip 状态级函数；advance 不再自动确认
backend/research_pipeline/store.py           # 新增：PipelineStateRepository（SQLite）+ SqliteStateStore
backend/research_pipeline/router.py          # 新增 confirm/skip 端点；store_factory 懒加载；init 幂等
backend/main.py                              # 注入 store_factory
backend/tests/unit/test_research_pipeline/
    test_checkpoints.py                      # 更新为显式确认语义
    test_pipeline_store.py                   # 新增
    test_router.py                           # 新增
```

### 前端

```
src/shared/api/researchPipelineApi.ts        # confirmCheckpoint / skipCheckpoint
src/features/research-workspace/types.ts     # CheckpointView 增加 note
src/features/research-workspace/researchWorkspaceStore.ts
                                             # completeStageAndAdvance / skipStageAndAdvance
src/features/research-workspace/components/StageGateBar.tsx  # 新增：确认/跳过/推进底栏
src/features/research-workspace/stages/*.tsx # 9 个阶段接入 StageGateBar
src/App.tsx                                  # 删除重复的 /research 路由注册
electron/commandRoutes/research_pipeline.ts  # 2 个新 IPC 命令
electron/ipc-manifest.json                   # 对应契约条目
```

### 文档

```
docs/technical/186-research-pipeline-evidence-loop.md  # 状态机/持久化/确认语义
```

---

## 技术方案

### 1. 持久化模型（T1）

两张表，`ensure_schema` 建表（与 ideation 仓储同风格，不引入迁移框架）：

```sql
CREATE TABLE IF NOT EXISTS research_pipelines (
    project_id TEXT PRIMARY KEY,
    current_stage TEXT NOT NULL,
    status TEXT NOT NULL,
    revision_round INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_pipeline_checkpoints (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    user_decision TEXT,
    note TEXT,
    revision_round INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rp_checkpoints_project
    ON research_pipeline_checkpoints(project_id);
```

写入：事务内 `INSERT OR REPLACE` 流水线行 + 逐个 `INSERT OR REPLACE` checkpoint 行
（checkpoint 只追加/改状态，不删除历史）。读取：按 `created_at, rowid` 装配 `PipelineState`。

`SqliteStateStore` 暴露与现有 `StateStore` 相同的异步接口（`save` / `get`），
内部直接调用同步仓储方法（与 `research_ideation` router 相同风格，py38 兼容、无需 to_thread）。

### 2. Checkpoint 语义（T2）

- 新增 `MANDATORY_STAGES = frozenset({PRE_INTEGRITY, REVIEW, POST_INTEGRITY})`。
- `confirm_stage_checkpoint(state, checkpoint_id, decision=None, note=None) -> PipelineState`
  - checkpoint 必须属于 `state.current_stage` 且为 PENDING，否则 `CheckpointError`。
- `skip_stage_checkpoint(state, checkpoint_id, reason) -> PipelineState`
  - `reason` 必填（空串/空白 → `CheckpointError`）；MANDATORY 阶段 → `CheckpointError`。
- `advance_pipeline(state, target_stage, user_decision=None)`
  - **不再自动确认**：当前阶段 checkpoint 必须已 CONFIRMED/SKIPPED，否则 `CheckpointError("阶段 X 尚未确认")`。
  - 转换合法性、revision_round 递增、FINALIZE → COMPLETED 逻辑不变。

`CheckpointRecord` 增加 `note: Optional[str] = None`（用户确认备注/跳过理由），
DTO 与前端类型同步。

### 3. REST 契约（T3）

| 端点 | 行为 |
|---|---|
| `POST /init` | 已存在则返回现有状态（幂等，不重置） |
| `GET /{project_id}` | 从存储读取 |
| `POST /{project_id}/checkpoints/{cp_id}/confirm` | `{decision?: str, note?: str}` → 确认 |
| `POST /{project_id}/checkpoints/{cp_id}/skip` | `{reason: str}` → 跳过（reason 必填） |
| `POST /{project_id}/advance` | 要求当前阶段已确认/跳过；REVIEW 的 `decision` 可省略（回退用 checkpoint 记录值） |

`create_research_pipeline_router(llm_provider=None, store=None, store_factory=None)`：
`store_factory` 懒加载（避免 import 期建库，与 `_research_repo` 等一致）；
显式 `store` 供测试注入。

### 4. 前端门禁条（T4）

`StageGateBar`（阶段内容区底部固定条）：
- 显示当前阶段 checkpoint 状态；
- PENDING 时：备注输入（可选）+「确认并进入下一阶段」主按钮 +
  「跳过本阶段」（非 MANDATORY 才显示；`window.prompt` 收集理由，空理由拒绝）；
- 已确认但未推进（例如确认后网络失败）：显示「进入下一阶段」重试按钮。

Store 新增：
- `completeStageAndAdvance({ decision?, integrityPassed?, note? })`：
  找当前阶段 PENDING checkpoint → confirm → advance（两步失败时保留错误，可重试）。
- `skipStageAndAdvance(reason)`：skip → advance。

各阶段接线：
- Ideation/Literature/Planning/Writing：底栏默认备注 + 确认推进。
- IntegrityCheckPanel：`completeStageAndAdvance({ integrityPassed })`。
- ReviewStage：`completeStageAndAdvance({ decision: report.decision })`。
- RevisionStage：「进入终检」→ `completeStageAndAdvance()`。

---

## 实施步骤

### Task 1：CheckpointRecord 增加 note 字段 + DTO 同步

- [x] models.py：`CheckpointRecord.note: Optional[str] = None`，`to_dict()` 输出 `note`。
- [x] router.py `CheckpointDTO` 增加 `note`；`_checkpoint_dto` 透传。
- [x] 前端 `types.ts` `CheckpointView.note: string | null`。
- [x] 测试：`test_checkpoints.py` 增加 note 序列化断言。

### Task 2：SQLite 仓储 + SqliteStateStore

- [x] 新增 `backend/research_pipeline/store.py`：
  - `PipelineStateRepository(db)`：`ensure_schema` / `get(project_id)` / `save(state)`。
  - `SqliteStateStore(repo)`：`async save/get`（内部直接调用仓储）。
  - 序列化/反序列化与 `PipelineState` / `CheckpointRecord` 对齐，时间戳 ISO 格式。
- [x] 新增 `backend/tests/unit/test_pipeline_store.py`：
  - 空库 get → None；save → get 往返一致（含 checkpoints/note/revision_round）；
  - 新仓储实例读旧数据（持久化）；
  - save 两次（checkpoint 状态变更）→ 更新生效、历史不丢；
  - 非法 stage/status 数据 → 宽容跳过或明确忽略（不崩溃）。

### Task 3：checkpoint 语义重构

- [x] `checkpoints.py`：
  - `MANDATORY_STAGES`、`find_current_checkpoint(state)` 辅助函数；
  - `confirm_stage_checkpoint` / `skip_stage_checkpoint`；
  - `advance_pipeline` 移除自动确认，要求已决策。
- [x] 更新 `test_checkpoints.py`：
  - 原 `test_advance_pipeline_confirms_and_creates_next` → 改为"未确认时 advance 抛 CheckpointError"；
  - 新增：确认后推进、跳过（带理由）后推进、MANDATORY 不可跳过、空理由拒绝、
    confirm 非当前阶段/非 PENDING 拒绝、note 记录。

### Task 4：router 端点 + 幂等 init

- [x] `router.py`：
  - `ConfirmCheckpointRequest {decision?: str, note?: str}`、
    `SkipCheckpointRequest {reason: str}`；
  - 两个 checkpoint 端点；`advance` 的 decision 回退用 checkpoint.user_decision；
  - `store_factory` 懒加载；`/init` 已存在直接返回。
- [x] 新增 `backend/tests/unit/test_router.py`（TestClient + 临时 SQLite 或注入内存 store）：
  - init → get 一致；重复 init 幂等；
  - advance 在未确认时 409；confirm 后 advance 200；
  - skip 无理由 422/409；MANDATORY 阶段 skip 409；
  - REVIEW 决策记录：confirm(decision=minor) → advance 到 revision；
  - 全链路 IDEATION→LITERATURE→…→REVIEW 冒烟。
- [x] `backend/main.py`：`_pipeline_repo()` + `store_factory` 注入。

### Task 5：前端 API / IPC / store 动作

- [x] `researchPipelineApi.ts`：`confirmCheckpoint` / `skipCheckpoint`。
- [x] `electron/commandRoutes/research_pipeline.ts` + `ipc-manifest.json`：
  `research_pipeline_confirm_checkpoint` / `research_pipeline_skip_checkpoint`。
- [x] `researchWorkspaceStore.ts`：
  - `completeStageAndAdvance` / `skipStageAndAdvance`；
  - 更新头部注释（不再说"不持久化"）。
- [x] `__tests__/researchWorkspaceStore.test.ts` 增加用例：
  confirm→advance 调用顺序、confirm 失败不 advance、skip 必带理由。

### Task 6：StageGateBar 与 9 阶段接线

- [x] 新增 `components/StageGateBar.tsx`（含状态展示/备注/确认/跳过）。
- [x] Ideation / Literature / Planning / Writing 四个阶段底部接入。
- [x] IntegrityCheckPanel / ReviewStage / RevisionStage 改用 `completeStageAndAdvance`。
- [x] 删除 `App.tsx` 重复 `/research` 路由。
- [x] 前端测试：StageGateBar 渲染 + store 集成（vitest）。

### Task 7：文档与验证

- [x] `docs/technical/186-research-pipeline-evidence-loop.md`：更新状态机/持久化/确认语义。
- [x] 本计划勾选完成项。
- [x] 运行：backend `pytest tests/unit/test_research_pipeline -q`；
  frontend `npx vitest run src/features/research-workspace`；`ruff check backend/research_pipeline`。

---

## 风险评估与依赖

| 风险 | 应对 |
|---|---|
| **语义变更破坏既有调用方**：`advance` 不再自动确认，现有测试/前端依赖旧行为 | 同 PR 内全部更新（测试 + 9 阶段 UI）；router 层 409 带明确提示 |
| **win7 / py38 兼容** | 不用 `datetime.UTC` / `asyncio.to_thread` / `tuple[...]` 注解；沿用现有 `# noqa: UP017` 风格 |
| **SQLite 并发** | 沿用 `_SQLITE_LOCK` + 事务模式；状态写入低频（用户点击），无热点 |
| **架构棘轮 / schema 测试** | 新增文件后跑相应基线测试；如触发棘轮，按仓库规范更新 baseline |
| **前端门禁 UX 打断流程** | 确认/推进合一主按钮（一次点击完成两步），备注可选；跳过才需要理由 |
| **依赖** | 无新依赖；复用 SQLite/现有组件 |

---

## 后续里程碑（不在本 PR）

- **P0-2**：literature HTTP API + UI 文献阶段接管（run 管理/护照/claims 展示）
- **P0-3**：阶段产物链 + 护照贯穿（project_id ↔ 护照绑定，handoff 合同）
- **P0-4**：分节写作 + 引用强制 + 汇编
- **P1**：诚信门禁结构化 / 审稿互盲并行 / 修订闭环
- **P2/P3**：选题真实文献、评测基准、健壮性小项
