# 科研流水线阶段产物链与护照贯穿（P0-3）

> 2026-12-05 新增。为 9 阶段流水线建立**产物链（handoff 合同）**：每个阶段产出了什么、
> 落在哪里、哈希是什么，可从项目维度回看；同时修复「写作会话按 mtime 猜护照」的绑定错位问题，
> 并让写作大纲消费已核验 claims。
> 计划：`docs/plans/2026-12-05_research-pipeline-artifact-chain.md`（已完成）。

## 一、Handoff 合同（`backend/research_pipeline/handoff.py`）

阶段 → 允许产物 kind 的白名单，写入产物必须通过 `validate_stage_kind`（跨阶段串产物 → 400）：

| 阶段 | 允许 kind |
|---|---|
| ideation | `rq_brief` |
| literature | `literature_run` / `passport` |
| planning | `outline` |
| writing | `draft` |
| pre_integrity / post_integrity | `integrity_report` |
| review | `review_report` |
| revision | `revision_delta` |
| finalize | `export` / `process_record` / `presentation` |

## 二、产物登记（`backend/research_pipeline/artifacts.py`）

表 `research_pipeline_artifacts`：`id`(uuid) / `project_id` / `stage` / `kind` /
`path`(nullable) / `sha256`(nullable) / `metadata_json` / `created_at`，索引 (project_id, stage)。
`PipelineArtifactRepository` + `SqliteArtifactStore`（main.py 注入）+ `MemoryArtifactStore`（测试默认）。

REST：
- `POST /api/v1/research-pipeline/{project_id}/artifacts` `{stage, kind, path?, sha256?, metadata?}`
- `GET  /api/v1/research-pipeline/{project_id}/artifacts?stage=`

前端在产物生成时登记（失败静默，不阻塞主流程）：
- 构思：RQ Brief 就绪 → `rq_brief`（问题/假设数/种子文献数；按项目+问题去重）
- 文献：生成护照 → `literature_run`（path=run_id）+ `passport`（path=zip/dir，metadata=counts）
- 审稿：审稿完成 → `review_report`（decision/findings/roadmap 快照）
- 完整性：检查完成 → `integrity_report`（passed/failure/suspected；预/终检按 stage 区分）

SourcePanel 新增「产物链」区块（阶段标注 + 简短路径 / metadata 摘要，可刷新）。

## 三、护照显式绑定（research_project）

- 表 `research_project_passports`：`project_id`(PK) / `passport_dir` / `run_id` /
  `manifest_sha256` / `bound_at`。
- `POST /api/v1/research-projects/{id}/passport` `{workspace_path, run_id}`：
  解析 `run/export/passport`（run_id 正则 + 越界校验）→ `verify_passport` 哈希校验 →
  记录 manifest sha256 并绑定。`GET` 返回绑定。
- `POST /{id}/writing-session`：**优先使用显式绑定的护照**；无绑定时回退 legacy
  mtime 解析并把结果落库（`passport_source: bound | mtime_fallback`），
  避免多项目共用 workspace 时绑错。

## 四、写作输入加深

> 注：research_writing 模块目前仅 main 分支存在；win7 待该模块同步后再获得本节能力。

- `PassportBundle` 新增 `claims`（读护照内 claims.jsonl）。
- 大纲提示词新增「已核验 claims」段：`[verdict] 文本`，最多 20 条、每条截断 120 字；
  无 claims 时提示词与旧行为一致。

## 五、测试

- 后端：`tests/unit/test_research_pipeline_artifacts.py`（handoff 校验 / 仓储持久化 /
  路由 record-list / 跨阶段拒绝 / 404）；`tests/research_project/test_passport_binding.py`
  （绑定/校验/篡改拒绝/写作会话优先绑定/legacy 回退落库）；
  `tests/research_writing/test_inputs.py`（claims 装载）、`test_outline.py`（提示词注入）。
- 前端：`LiteratureStage.test.tsx`（护照生成 → 双产物登记）、`SourcePanel.test.tsx`
  （产物链渲染/空态）。
- 本轮回归：research_pipeline + research_project + research_writing + IPC contract 合计 255 passed。

## 六、相关文档

- [§193 科研流水线状态机与 checkpoint 推进闭环](./193-research-pipeline-state-machine.md)
- [§195 文献调研 HTTP API 与科研工作区接管](./195-literature-http-api.md)
- [§190 科研流水线证据闭环](./190-research-pipeline-evidence-loop.md)（护照 v2 累积区）
