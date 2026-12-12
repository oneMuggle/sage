# 文献调研 HTTP API 与科研工作区接管（P0-2）

> 2026-12-05 新增。把 literature 流水线内核（§182）暴露为一等 REST API，并让科研工作区「文献」阶段接管真正的调研 run。
> 计划：`docs/plans/2026-12-05_research-pipeline-literature-api.md`（已完成）。

## 一、背景

P0-1（§190）之后 9 阶段流水线可端到端推进，但「文献」阶段仍是项目资料管理（贴文本），
内核（五契约 / 8 校验器 / 护照 v2）只能通过 `literature_pipeline` agent 工具使用。
本 PR 补上 HTTP 面与 UI 接管。

## 二、REST 契约（`/api/v1/literature-runs`）

运行目录固定 `<workspace_path>/.sage/literature_runs/<run_id>`（与工具层一致）。

| 端点 | 说明 |
|---|---|
| `POST ""` | `{workspace_path, topic, site_id?}` 创建 run；site_id 缺省时仅当恰好一个 profile 可用才自动选取，否则 400（站点中立性） |
| `GET ""` | `?workspace_path=&limit=` 列出 run（含 `updated_at`） |
| `GET "/{run_id}"` | `run_status` + `recovery` |
| `GET "/{run_id}/next"` | 导航器 `Step`（command / llm_step / user_step / terminal） |
| `POST "/{run_id}/scope"` | `{answer}` 写 `scope.json`（内核用户答案格式：`answer` 非空） |
| `POST "/{run_id}/prepare"` | LLM 阶段 prepare → `ProvenanceRequest` |
| `POST "/{run_id}/record"` | LLM 阶段 record（五契约校验，拒绝以 `ok=false` 返回） |
| `POST "/{run_id}/run"` | 确定性阶段 assemble / gates / export |
| `POST "/{run_id}/validate"` | 校验器报告 |
| `POST "/{run_id}/passport"` | 护照 v2 manifest（含 counts / integrity / paths） |

另有 `GET /api/v1/literature-sites` → `{sites: [{id, name}]}`（profile 列表，供 UI 选择）。

安全与错误映射：
- `workspace_path` 必须为已存在目录；`run_id` 须匹配 `^[A-Za-z0-9._-]+$` 且 resolve 后不越出运行根。
- `PipelineError` → 400（`path_escape` / 未知 stage / 契约拒绝）；`invalid_run` / 缺目录 → 404；护照异常 → 500。
- 站点字面量不得出现在 `backend/literature/`（`test_literature_no_site_literals.py` 守卫）。

## 三、内核复用

- `run_store.create_run_with_retry(root, topic, site_id)`：工具与路由共用的同秒撞目录重试（`run_id_base` 参数保留工具层测试的固定时钟缝）。
- 路由只调用内核公开函数（navigator / transactions / commands / validators / passport），不复制语义、不直接改产物。
- scope 确认写 `{"answer": ..., "confirmed_at": ..., "source": "ui"}`，与 `phases._scope_ok` 契约一致。

## 四、前端

- `src/shared/api/literatureApi.ts`：10 + 1（站点列表）个 IPC 客户端。
- `projectApi.getLocation(id)` → IPC `projects_location` → 既有只读端点
  `GET /api/v1/projects/{id}/location`（不建会话、不刷新最近打开时间）。
- `LiteratureStage` 两标签页：
  - **调研运行**（`components/literature/RunsPanel.tsx`）：选择/新建 run（含站点下拉）、
    状态卡（queries/papers/evidence/claims + 核验指示灯 + 降级横幅）、
    user_step 范围确认、llm_step 执行指引 + 「复制执行指令」、command 步一键执行、
    terminal 状态 +「生成护照」+ manifest 摘要。
  - **项目资料**（`components/literature/MaterialsPanel.tsx`）：原资料管理功能保留。
- StageGateBar：文献阶段 `disabledReason` = `next.kind !== terminal` 或终态为失败类时
  「文献流水线尚未完成：<步骤>」；`done / completed_degraded` 才允许确认推进。

## 五、非目标（后续）

- LLM 步骤自动执行（后端 auto-executor）—— 当前由智能体按「复制执行指令」走
  prepare → prompt → record。
- PDF 全文解析、claim 跳转定位。
- 文献 run ↔ research_project 护照自动绑定（P0-3）。

## 六、测试

- 后端 `tests/unit/test_literature_router.py`（16 例）：创建/列表/状态/导航、scope 必填与推进、
  prepare request、record 契约拒绝、未知 stage、run_id 穿越、未知 run、assemble 集成、护照 manifest、
  站点自动选取 / 站点列表。
- 前端 `__tests__/LiteratureStage.test.tsx`（5 例）：工作区解析、范围确认、命令步执行、终态门控。
- IPC contract 覆盖新增 11 个命令；`test_literature_no_site_literals.py` 回归通过。

## 七、相关文档

- [§182 文献调研流水线内核](./182-literature-pipeline-kernel.md)
- [§186 科研流水线证据闭环](./186-research-pipeline-evidence-loop.md)
- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
