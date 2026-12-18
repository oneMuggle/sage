# 规划大纲持久化（P2-8）

## 背景与目标

对标评估（2026-12-14）P2-8「状态一致性小修：规划大纲持久化」。当前规划阶段
（`PlanningStage`）的章节大纲只存在前端 Zustand store（`researchWorkspaceStore.outline`），
刷新页面 / 重启应用 / 重新打开项目即丢失（doc §188 的「本地态不持久化」已知限制）。

目标：规划大纲按项目持久化到后端 SQLite——重新打开项目自动恢复，编辑后自动保存。

## 涉及的文件与模块

后端
- 新增 `backend/research_pipeline/outline_store.py`：
  - `normalize_outline_items(raw)` 纯函数校验（0–100 项，`{id?, title, level}`；
    title 非空 ≤200 字符；level ∈ {1,2,3}；缺 id 自动生成 uuid4 hex）→ `ValueError` 中文消息。
  - `MemoryPlanningOutlineStore`（测试 / 缺省内存实现）与 `PlanningOutlineRepository`（SQLite
    表 `research_pipeline_outlines(project_id PK, outline_json, updated_at)`，幂等 CREATE）。
- 新增 `backend/research_pipeline/outline_router.py`：`create_planning_outline_router(store_getter)`
  子路由（架构棘轮：主 router 748 行，不直接在主文件加端点）：
  - `GET  /api/v1/research-pipeline/{project_id}/planning-outline` → `{project_id, items, updated_at|null}`
  - `PUT  /api/v1/research-pipeline/{project_id}/planning-outline` body `{items: [...]}` →
    校验（非法 400）→ 保存并返回同形状（`updated_at` 为 ISO 时间）。
- 修改 `backend/research_pipeline/router.py`：`create_research_pipeline_router` 增可选参数
  `outline_store` / `outline_store_factory`（缺省工厂惰性经 `get_database()` 建 SQLite 仓储，
  不修改 `main.py`），在 `/{project_id}` 路由前 include 子路由；模块 docstring 端点列表补充。
- 测试：新增 `backend/tests/unit/test_research_pipeline/test_planning_outline.py`。

前端
- `src/features/research-workspace/types.ts`：`PlanningOutlineItemView` / `PlanningOutlineView`。
- `src/shared/api/researchPipelineApi.ts`：`getPlanningOutline(projectId)` /
  `savePlanningOutline(projectId, items)`。
- `electron/commandRoutes/research_pipeline.ts`：2 个新 IPC
  `research_pipeline_get_planning_outline`（GET）/ `research_pipeline_save_planning_outline`（PUT），
  重新生成 `electron/ipc-manifest.json`（539 条）。
- `src/features/research-workspace/researchWorkspaceStore.ts`：
  - `openProject` 成功装载流水线状态后 `await loadOutline(projectId)`（fail-open：
    失败保留空列表；仅在仍为当前项目时写入，防串项目）；
  - `addOutlineItem / updateOutlineItem / removeOutlineItem / moveOutlineItem` 变更后
    防抖 300ms 调 `savePlanningOutline`（同项目连续编辑合并为一次 PUT）；保存失败写
    store `error`（不阻塞本地编辑，下次编辑重试）；关闭/切换不删除后端数据。
- 测试：`researchWorkspaceStore.test.ts`（mock 补 2 个方法 + 新增「打开项目恢复大纲」/
  「大纲编辑防抖保存」/「保存失败写 error」）；`PlanningStage.test.tsx`（mock 保存方法避免
  定时器污染）。

文档
- `docs/technical/188-research-workspace-ui.md`：更新「本地态不持久化」限制（规划大纲已落盘，
  仅本地草稿回退仍内存态）。
- `docs/technical/190-research-pipeline-state-machine.md`：端点表补 planning-outline（GET/PUT）
  与持久化说明（新增表）。
- `docs/technical/README.md` 188/190 行简介；`research-project` SKILL.md 如有本地态表述同步。

## 技术方案

- **存储**：新表 `research_pipeline_outlines(project_id TEXT PRIMARY KEY, outline_json TEXT
  NOT NULL, updated_at TEXT NOT NULL)`，`ensure_schema` 幂等建表；`get` 读 JSON 损坏时
  返回 None（读侧 fail-open）；`save` 用 `INSERT OR REPLACE` + ISO UTC 时间。
- **校验**：请求体 `{items: [{id?, title, level}]}`：items 必须是数组且 ≤100；每项必须是
  对象；title strip 后非空且 ≤200；level 必须是 int（非 bool）且 ∈ {1,2,3}；id 可省略或空白
  （自动生成 uuid4 hex），显式 id 须为 str ≤128 字符；重复 id 去重保留首个（保证前端 key 稳定）。
  `items` 以原始值传给 `normalize_outline_items`（避免 Pydantic 宽松转换）。非法 → 400
  中文 detail；顶层 `items` 缺失/非数组 → 422。
- **路由响应**：`GET` 无记录时返回 `items: []`、`updated_at: null`；`PUT` 返回保存后的
  `{project_id, items, updated_at}`。

## 实施步骤

- [x] 步骤 1：outline_store.py（normalize / Memory / SQLite 仓储）+ 单测
- [x] 步骤 2：outline_router.py 子路由 + router.py 接线（缺省工厂内置，main.py 不改）+ 路由测试
- [x] 步骤 3：前端 types / API / IPC / manifest
- [x] 步骤 4：store openProject 装载 + 防抖持久化 + 前端测试
- [x] 步骤 5：文档（§188 / §190 / README）
- [ ] 步骤 6：代码审查修复、双分支 PR、CI、合并

## 验收

- 后端：normalize 校验（空/超限/非法 level/空 title/重复 id）；SQLite 读写与幂等建表；
  GET 空态 / PUT 保存 / GET 恢复 / 400 / 持久化跨仓储实例（重建 repository 仍可读）。
- 前端：`openProject` 恢复大纲；增删改移后防抖调用 `savePlanningOutline`（同一 tick 多次
  编辑只发一次）；保存失败写 error；现有 research-workspace 测试全绿。
- IPC manifest 539 且契约测试通过；py38 兼容、ruff、typecheck、eslint、prettier、
  架构棘轮通过。
