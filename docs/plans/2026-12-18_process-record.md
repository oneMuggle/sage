# 过程记录（Process Record）：过程日志 + 修订轨迹 + AI 自省摘要（P2-7）

## 背景与目标

对标评估（2026-12-14）P2-7：「增加『过程记录』阶段（过程日志 + AI 自省摘要 + 修订轨迹可视化）」，
参考 ARS Stage 6 Process Summary（`academic-pipeline/references/process_summary_protocol.md`：
Paper Creation Process Record + AI Self-Reflection）。

**设计取舍**：不新增第 10 个状态机阶段（避免改动 9 阶段状态机、前端门禁、护照/产物链合同与
大量阶段计数测试）；以**定稿阶段可生成的过程记录交付物**落地同一能力：

- **确定性部分**（不调 LLM）：由已有持久化事实拼装——`research_pipelines` +
  `research_pipeline_checkpoints`（阶段/状态/用户决策/备注/轮次/时间）+ 产物链
  `research_pipeline_artifacts`（stage/kind/path/metadata/时间）→ 过程日志、时间线、
  过程统计与修订/审稿轨迹（返工 checkpoint 数、跳过列表、修订轮次、审稿报告决策序列、
  完整性报告数、产物计数），并渲染为 Markdown；
- **AI 自省摘要**（可选、LLM 严格 JSON）：基于确定性事实写行为概述 / 做得好的 /
  不足与偏差 / 建议，硬约束「只依据给定事实、不得编造、无记录写无记录」；
- 新产物 kind `process_record` 加入 FINALIZE handoff 白名单（可登记产物链）。

## 涉及的文件与模块

后端
- 新增 `backend/research_pipeline/process_record.py`（纯函数 + LLM 自省）：
  - `build_process_record(state, artifacts)` → `{project_id, generated_at, pipeline, stages,
    timeline, artifacts, statistics, reflection}`；
  - `render_process_record_markdown(record)` → Markdown 文本（五节：阶段过程日志 /
    修订与审稿轨迹 / 产物链 / 时间线 / AI 自省摘要）；
  - `build_reflection_prompt(record)` / `parse_reflection(raw)`（严格 JSON，容忍 ```json 围栏，
    字段校验与截断）/ `generate_reflection(llm_call, record)`；
  - `ReflectionParseError(ValueError)`。
- 新增 `backend/research_pipeline/process_record_router.py` 子路由（架构棘轮：主 router 775 行）：
  - `GET  /api/v1/research-pipeline/{project_id}/process-record` → 确定性记录（reflection=None），
    含 `markdown`；
  - `POST /{project_id}/process-record` body `{with_reflection?: true}` → 同上；为 true 时调 LLM
    生成自省摘要（无 LLM 503 / 解析失败 422 / LLM 调用失败 502）；流水线未初始化 404。
- 修改 `backend/research_pipeline/router.py`：`create_research_pipeline_router` 挂载子路由
  （传 state/artifact store 与 `_resolve_llm`）；docstring 端点列表补充。
- 修改 `backend/research_pipeline/handoff.py`：FINALIZE 允许 kind 追加 `process_record`。
- 测试：新增 `backend/tests/unit/test_research_pipeline/test_process_record.py`。

前端
- `src/features/research-workspace/types.ts`：`ProcessRecordView` 等类型。
- `src/shared/api/researchPipelineApi.ts`：`getProcessRecord(projectId)` /
  `generateProcessRecord(projectId, withReflection?)`。
- `electron/commandRoutes/research_pipeline.ts`：2 个新 IPC
  `research_pipeline_get_process_record`（GET）/ `research_pipeline_generate_process_record`（POST），
  重新生成 `electron/ipc-manifest.json`（541 条）。
- 新增 `src/features/research-workspace/components/ProcessRecordPanel.tsx`（挂 FinalizeStage）：
  生成过程记录（确定性）→ Markdown 预览 + 下载 .md；「生成 AI 自省摘要」按钮（LLM）→ 更新预览；
  生成成功登记产物 `finalize/process_record`（catch 忽略）。
- 测试：`FinalizeStage.test.tsx` 新增用例。

文档
- `docs/technical/190-research-pipeline-state-machine.md`：新增 §十一 过程记录（原 §十一/§十二
  顺延），§四 REST 契约补端点；`docs/technical/README.md` 190 行；`research-project` SKILL.md
  能力列表补过程记录。

## 技术方案

- **记录结构**：
  - `stages`: 按 `PIPELINE_STAGE_ORDER` 列出出现过的阶段
    `{stage, checkpoints[{status,user_decision,note,revision_round,created_at,confirmed_at}], artifact_count}`；
  - `timeline`: checkpoint 创建 / 确认 / 跳过 + 产物登记事件按时间升序（上限 200）；
  - `statistics`: `stages_visited / checkpoints_total / checkpoints_confirmed / checkpoints_skipped /
    checkpoints_pending / rework_checkpoints（重复阶段额外 checkpoint 数）/ skips[] /
    revision_round / review_reports / review_decisions[]（取自 review_report artifact metadata）/
    integrity_reports / artifact_counts{} / artifacts_total`。
- **Markdown 渲染**：纯函数、确定性；自省摘要为 null 时写「（尚未生成）」。
- **AI 自省**：prompt 附事实 JSON（截断 4000 字符）；解析要求 `behavior_summary` 非空字符串，
  三个列表各 ≤8 条、每条 ≤300 字符（截断），非法形状抛 `ReflectionParseError`。

## 实施步骤

- [x] 步骤 1：process_record.py（构建 / 渲染 / 自省 prompt 与解析）+ 单测
- [x] 步骤 2：process_record_router.py + router.py 挂载 + handoff 追加 kind + 路由测试
- [x] 步骤 3：前端 types / API / IPC / ProcessRecordPanel + FinalizeStage 挂载 + manifest
- [x] 步骤 4：前端测试
- [x] 步骤 5：文档（§190 / README / SKILL.md）
- [ ] 步骤 6：代码审查修复、双分支 PR、CI、合并

## 验收

- 后端：build_process_record 统计与时间线正确（含返工 checkpoint、跳过理由、审稿决策序列）；
  markdown 含各节；parse_reflection 边界（围栏 / 缺字段 / 非字符串列表 / 截断）；
  GET 200、POST with_reflection=true 200/503/422/502、未初始化 404、handoff kind 合法。
- 前端：FinalizeStage 面板生成记录并显示 Markdown、生成自省摘要调用 POST、下载 .md；
  IPC contract 与 manifest 541 通过。
- py38 兼容、ruff、typecheck、eslint、prettier、架构棘轮通过。
