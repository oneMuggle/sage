# 科研流水线 P0-2：literature 内核 HTTP API + UI 文献阶段接管

> 2026-12-05 · feat/research-literature-api
> 前序：`2026-12-04_research-pipeline-closure.md`（P0-1 推进闭环，已完成）
> 内核：`backend/literature/pipeline/`（导航器 + 五契约 + 有界恢复）、`backend/tools/literature_pipeline_tool.py`

---

## 背景与目标

P0-1 之后 9 阶段流水线可端到端推进，但「文献」阶段仍名不副实：UI 只是项目资料管理
（贴文本），而 literature 内核（五契约、8 校验器、护照 v2、500+ 单测）只能通过
agent 工具使用，没有任何 HTTP 入口，科研工作区完全看不到检索/证据/claims。

本 PR 把 literature 内核暴露为一等 REST API，并让科研工作区「文献」阶段接管真正的
调研 run（创建、导航、范围确认、确定性阶段执行、状态/护照展示）。

### 目标

- **T1**：`backend/literature/router.py`——create / list / status / next / scope / prepare /
  record / run / validate / passport 十个端点，薄封装内核，不改内核语义。
- **T2**：`run_store` 抽出 `create_run_with_retry` + `is_valid_run_id`，工具与路由共用。
- **T3**：前端 `literatureApi` + 9 个 IPC 契约 + `projects_location`（复用既有
  `GET /projects/{id}/location` 只读端点）解析 workspace。
- **T4**：`LiteratureStage` 重写：调研运行面板（新建/选择 run、阶段进度、范围确认、
  命令步执行、状态/claims/核验展示、护照生成）＋「项目资料」标签页保留原功能。
- **T5**：StageGateBar 在文献阶段按 `next.kind === terminal` 门控推进。
- **T6**：测试（后端路由单测 + 前端组件/API 测试）+ 文档 §191。

### 非目标（后续）

- LLM 步骤的自动执行（search/evidence/outline/分节草稿仍由智能体按 `next` 指引执行；
  UI 展示步骤说明并提供「复制执行指令」；后端 auto-executor 留给 P1）
- PDF 全文解析、claim 跳转定位
- 文献 run 与 research_project 护照的自动绑定（P0-3）

---

## 技术方案

### 1. REST 契约（prefix `/api/v1/literature-runs`）

运行目录固定为 `<workspace_path>/.sage/literature_runs/<run_id>`（与工具层一致）。

| 端点 | 请求 | 返回 |
|---|---|---|
| `POST ""` | `{workspace_path, topic, site_id?}` | `{run_id, topic, site_id, workspace_path}` |
| `GET ""` | query `workspace_path, limit=50` | `{runs:[{run_id,topic,status,created_at,updated_at}], skipped}` |
| `GET "/{run_id}"` | query `workspace_path` | `run_status + recovery + provenance 标记` |
| `GET "/{run_id}/next"` | query `workspace_path` | `Step.to_dict()`（恰好一步） |
| `POST "/{run_id}/scope"` | `{workspace_path, answer}` | 写 `scope.json`，返回 `{step}` |
| `POST "/{run_id}/prepare"` | `{workspace_path, stage}` | `ProvenanceRequest.to_dict()` |
| `POST "/{run_id}/record"` | `{workspace_path, stage, result}` | `RecordOutcome.to_dict()` |
| `POST "/{run_id}/run"` | `{workspace_path, stage}` | 命令阶段摘要 `{stage,ok,artifacts,errors,warnings,degraded}` |
| `POST "/{run_id}/validate"` | `{workspace_path, stage}` | 校验器报告 |
| `POST "/{run_id}/passport"` | `{workspace_path, make_zip?: true}` | passport manifest（含 counts/integrity/paths） |

安全：
- `workspace_path` 必须为已存在目录（`resolve()` 后 `is_dir()`）。
- `run_id` 用 `is_valid_run_id`（`^[A-Za-z0-9._-]+$`）校验，且 `resolve()` 后必须仍在
  运行根内（防穿越）。
- `PipelineError` → 400（`path_escape`/契约拒绝等）/ 404（`invalid_run`/未知 run）；
  未捕获异常 → 500 并记录日志。

### 2. 内核复用（不改语义）

- create 的「同秒撞目录 → -2/-3 重试」逻辑从工具层抽到
  `run_store.create_run_with_retry(root, topic, site_id)`；工具改为调用它。
- 其余端点直接调用 `navigator.next_step` / `transactions.prepare|record` /
  `commands.run_stage` / `validators.run_validators` / `passport.export_passport` /
  `run_store.list_runs|run_status|load_run`。
- scope 确认：写 `scope.json` = `{"answer": ..., "confirmed_at": iso, "source": "ui"}`；
  `phases._scope_ok` 只要求 `answer` 非空——与内核契约一致。

### 3. 前端

- `projectApi.getLocation(id)` → IPC `projects_location` → 既有
  `GET /api/v1/projects/{projectId}/location`（只读，不建会话）。
- `literatureApi`（10 个方法）→ `electron/commandRoutes/literature.ts` + manifest。
- `LiteratureStage` 两标签页：
  - **调研运行**：workspace 解析 → run 列表 + 新建；选中 run 后展示
    - 阶段进度（由 `next` + `status` has_* 推导）
    - scope_confirm → 范围编辑（预填 topic）+「确认范围」
    - llm_step → 步骤标题/输入输出路径 + 「复制执行指令」（提示在对话中走
      literature_pipeline prepare/record）
    - command → 「运行本阶段」（assemble/gates/export），展示摘要与降级横幅
    - terminal → 状态徽章（done / completed_degraded）+「生成护照」+ manifest 摘要
    - 状态卡：queries/papers/evidence/claims 计数、verification/metadata/ledger 指示灯
  - **项目资料**：保留原资料管理 UI（原功能不丢）。
- StageGateBar：文献阶段 `disabledReason` = `next.kind !== 'terminal'` 时
  「文献流水线尚未完成：<当前步骤>」。

### 4. 测试

- 后端 `test_literature_router.py`：create/list/status/next；scope 必填与确认后进入
  search；prepare 返回 request_id；record 错误 request_id 被契约拒绝；
  run unknown stage → 400；run_id 穿越 → 400；未知 run → 404；
  手工铺设 outline+分节后 `run assemble` 成功；passport 生成 manifest。
- 前端：`LiteratureStage.test.tsx`（新建/列表/scope 确认/命令运行/终态门控）；
  IPC contract 自动覆盖新命令。

---

## 实施步骤

### Task 1：run_store 辅助函数 + 工具复用

- [x] `run_store.py`：`RUN_ID_PATTERN`、`is_valid_run_id(run_id)`、
      `create_run_with_retry(root, topic, site_id, max_attempts=10)`。
- [x] `literature_pipeline_tool._do_create` 改为调用新函数（行为不变）。
- [x] 既有工具测试回归通过。

### Task 2：literature 路由

- [x] 新增 `backend/literature/router.py`（十个端点 + `_resolve_workspace` /
      `_resolve_run_dir` + 错误映射）。
- [x] `backend/main.py`：`app.include_router(create_literature_router())`。
- [x] 新增 `backend/tests/unit/test_literature_router.py`。

### Task 3：project location IPC

- [x] `electron/commandRoutes/projects.ts`（或对应域文件）新增 `projects_location`。
- [x] `electron/ipc-manifest.json` 同步。
- [x] `src/shared/api/projectApi.ts`：`getLocation(id): Promise<string>`（返回 path）。

### Task 4：literature 前端 API + IPC

- [x] `src/shared/api/literatureApi.ts`（create/list/get/next/scope/prepare/record/run/
      validate/passport）。
- [x] `electron/commandRoutes/literature.ts` + manifest（10 条）。

### Task 5：LiteratureStage 重写

- [x] 两标签页（调研运行 / 项目资料）；运行面板全部交互；StageGateBar 终态门控。
- [x] 新增组件测试 `LiteratureStage.test.tsx`。

### Task 6：文档与验证

- [x] `docs/technical/191-literature-http-api.md`（主文档 §191）+ README 索引。
- [x] 计划勾选；后端 pytest / ruff / py38；前端 vitest / tsc / eslint / prettier /
      IPC manifest / architecture 检查。

---

## 风险评估与依赖

| 风险 | 应对 |
|---|---|
| 内核契约被路由绕过（直接写文件） | 路由只调内核公开函数；scope.json 是内核规定的用户答案格式 |
| workspace 路径穿越 | run_id 正则 + resolve 后 relative_to 校验；workspace 必须已存在目录 |
| LLM 步骤无法在 UI 内自动执行 | 明确展示步骤与执行指令；auto-executor 留 P1 |
| 前端依赖 project location 只读端点 | 复用既有后端端点，仅补 IPC/客户端 |
| win7 同步 | py38 兼容（无新语法）、文档编号顺延 |
