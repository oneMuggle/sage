# 科研流水线状态机与 checkpoint 推进闭环

> 2026-12-04 新增。把 9 阶段科研流水线（`backend/research_pipeline/`）从"内存状态外壳"升级为**可持久化、显式确认、可在 UI 内端到端推进**的闭环。
> 设计参考：AR Score（`academic-research-skills`）的 FULL/SLIM/MANDATORY checkpoint 与 ResearchStudio 的磁盘状态编排。

## 一、9 阶段与转换规则

```
IDEATION → LITERATURE → PLANNING → WRITING → PRE_INTEGRITY → REVIEW → REVISION → POST_INTEGRITY → FINALIZE
                                                │ (FAIL → WRITING)  │ (accept → FINALIZE)
                                                └──────────────────┤ (minor/major → REVISION)
                                                                   └─ REVISION ↔ REVIEW（≤2 轮）
```

- 定义在 `models.py: PipelineStage` 与 `pipeline_state_machine.py: VALID_TRANSITIONS`。
- `MAX_REVISION_ROUNDS = 2`：进入 REVISION 时 `revision_round` 递增，超限后禁止 REVISION → REVIEW。
- `PRE_INTEGRITY` / `POST_INTEGRITY` 的 PASS/FAIL 决定下一阶段；`REVIEW` 的 `accept/minor/major` 决定去 FINALIZE 还是 REVISION，`reject` 终止推进（保持当前状态）。
- `get_next_stage(REVISION)` 默认返回 `POST_INTEGRITY`（终检主路径，2026-12-27 修复：此前 REVISION
  有两条出边必须显式 `target_stage`，而前端门禁条不传，导致「确认修订完成，进入终检」400）；
  重审路径 `REVISION → REVIEW` 仍须显式 `target_stage=review`（受 `revision_round` 上限约束）。

## 二、状态持久化（SQLite）

`backend/research_pipeline/store.py` 沿用 `research_ideation/store.py` 的加锁事务模式：

| 表 | 字段 |
|---|---|
| `research_pipelines` | `project_id`(PK) / `current_stage` / `status` / `revision_round` / `created_at` / `updated_at` |
| `research_pipeline_checkpoints` | `id`(PK) / `project_id` / `stage` / `status` / `created_at` / `confirmed_at` / `user_decision` / `note` / `revision_round` |
| `research_pipeline_outlines` | `project_id`(PK) / `outline_json` / `updated_at`（规划阶段章节树，见 §十；`backend/research_pipeline/outline_store.py`） |

- checkpoint 历史只追加/改状态，不删除；读取按 `created_at, rowid` 装配 `PipelineState`。
- 损坏行（未知 stage/status）读取时跳过并 `logger.warning`，不打断整体状态加载。
- `SqliteStateStore` 是与内存 `StateStore` 同构的异步外观（`save`/`get`），由 `main.py` 通过 `store_factory` 懒加载注入；测试可直接注入内存实现。
- `POST /init` 幂等：项目已存在时返回现有状态，不重置。

## 三、Checkpoint 语义（显式确认）

`backend/research_pipeline/checkpoints.py`：

- **MANDATORY 阶段**（`PRE_INTEGRITY` / `REVIEW` / `POST_INTEGRITY`）必须显式确认，**不可跳过**。
- `confirm_stage_checkpoint(state, cp_id, decision?, note?)`：确认当前阶段 PENDING checkpoint，记录决策与备注。
- `skip_stage_checkpoint(state, cp_id, reason)`：仅非强制阶段可用，**理由必填**（空白拒绝），理由写入 `note`。
- `advance_pipeline(state, target)`：**不再自动确认**——当前阶段 checkpoint 仍为 PENDING 时抛 `CheckpointError`（HTTP 409「阶段 X 尚未确认」）。
- REVIEW 的决策在 confirm 时写入 `user_decision`；advance 时若请求未带 `decision`，回退使用该记录值推断目标阶段。

## 四、REST / IPC 契约

| 端点 | 说明 |
|---|---|
| `POST /api/v1/research-pipeline/init` | 初始化（幂等） |
| `GET /api/v1/research-pipeline/{project_id}` | 查询状态（含 checkpoints 的 note） |
| `POST /{project_id}/checkpoints/{cp_id}/confirm` | `{decision?, note?}` → 确认当前阶段 |
| `POST /{project_id}/checkpoints/{cp_id}/skip` | `{reason}` → 跳过（强制阶段 409） |
| `POST /{project_id}/advance` | 推进（未确认 → 409） |
| `POST /{project_id}/integrity-check` | 7 模式完整性检查（不改变状态） |
| `GET /{project_id}/planning-outline` | 读取规划大纲（无记录 → `items: []`、`updated_at: null`；§十） |
| `PUT /{project_id}/planning-outline` | `{items: [{id?, title, level}]}` → 保存（语义非法 400 / 结构缺失 422） |
| `GET /{project_id}/process-record` | 确定性过程记录（过程日志 + 修订/审稿轨迹 + Markdown；§十一） |
| `POST /{project_id}/process-record` | `{with_reflection?: true}` → 过程记录 + 可选 AI 自省摘要（无 LLM 503 / 解析失败 422 / 调用失败 502） |

IPC 命令：`research_pipeline_confirm_checkpoint` / `research_pipeline_skip_checkpoint` / `research_pipeline_get_planning_outline` / `research_pipeline_save_planning_outline` / `research_pipeline_get_process_record` / `research_pipeline_generate_process_record`（`electron/commandRoutes/research_pipeline.ts` + `electron/ipc-manifest.json`）。

## 五、前端门禁条（StageGateBar）

`src/features/research-workspace/components/StageGateBar.tsx` 渲染在每个阶段视图底部：

- PENDING：可选备注 + 「确认并进入下一阶段」主按钮；非强制阶段显示「跳过本阶段」（`window.prompt` 收集理由）。
- 已确认/已跳过但未推进（如网络失败）：主按钮变为「进入下一阶段」重试。
- 各阶段前置条件通过 `disabledReason` 禁用主按钮（如写作阶段草稿为空、审稿阶段未运行审稿）。
- REVIEW 阶段把 `report.decision` 传给 confirm；完整性阶段把 `integrityPassed` 传给 advance。

Store 动作：`completeStageAndAdvance()`（confirm → advance 两步）与 `skipStageAndAdvance(reason)`；confirm 成功而 advance 失败时保留已确认状态以便重试。

## 六、测试

- `backend/tests/unit/test_research_pipeline/test_pipeline_store.py`：持久化往返、跨数据库实例读取、损坏行跳过、异步外观。
- `backend/tests/unit/test_research_pipeline/test_checkpoints.py`：确认/跳过/强制阶段/空理由/未确认不可推进。
- `backend/tests/unit/test_research_pipeline/test_router.py`：init 幂等、409 语义、REVIEW 决策流、完整性失败回退、跨 router 实例持久化。
- 前端：`researchWorkspaceStore.test.ts`（confirm→advance 顺序、失败不推进、skip 必带理由）、`StageGateBar.test.tsx`（渲染/强制阶段/禁用态）。

## 七、灵活起步：起始阶段选择（2026-12-15）

- `POST /init` 的 `start_stage` 接入 UI：项目选择器点击项目时先 `GET` 探测；未初始化 →
  弹出「选择起始阶段」（9 阶段、默认构思）→ `openProject(id, startStage)` 以指定阶段初始化；
  深链 `/research?project=<id>&stage=<stage>` 同语义（非法 stage 回落默认）。
- `researchWorkspaceStore.openProject(projectId, startStage?)`：仅 init 分支透传
  `init(projectId, startStage)`（旧调用不带第二参保持兼容）。
- 配合写作/预检/审稿阶段的「导入已有稿件」（§193 §八），已有论文可直接从预检/审稿阶段起步。

## 八、阶段回退与重置（2026-12-15）

- **reopen（回退/重做）**：`reopen_stage(state, target, reason=None)`（checkpoints.py）——
  仅允许 `target <= current`（向前跳越抛 `InvalidPipelineTransition`）；追加新 PENDING
  checkpoint（`reason` 写 note，历史保留）；`current_stage=target`、`status=ACTIVE`
  （终态也可重新激活）、保留 revision_round。
  `POST /{project_id}/reopen {target_stage, reason?}`（404 / 400 / 409）。
- **reset（重新开始）**：`POST /{project_id}/reset {start_stage?}`（默认 ideation）——
  `init_pipeline` 整体替换；仓储 `mutate(..., replace_checkpoints=True)` 在同一事务内
  清掉旧 checkpoint 行（`SqliteStateStore` / `PipelineStore` / 内存 `StateStore` 均支持该参数）；
  产物链、护照账本、写作会话不受影响。
- **对话工具**：`research_pipeline` 新增 `reopen`（target_stage 必填）与 `reset`
  （start_stage 可选）动作，注明属用户决策，仅明确要求时调用。
- **工作区 UI**：工具栏「重新开始」→ `StageSelectModal`（9 阶段选择）→ `resetPipeline`；
  回看历史阶段时出现横幅「正在回看 X（当前进行到 Y）」+「回到该阶段重做」（两步确认）→
  `reopenStage`，可「回到当前阶段」。`StageSelectModal` 同时被起始阶段选择复用。
- 前端 `researchPipelineApi.reopen/reset` + 2 个 IPC（manifest 523 条）。

## 九、单环节独立模式（2026-12-15）

不初始化 / 不推进 9 阶段流水线也能单独调用五个科研能力（对标 ARS modes；fact-check 2026-12-17 追加）：

| 能力 | 后端端点 | 依赖 |
|---|---|---|
| 模拟审稿 | `POST /api/v1/peer-review/run`（既有，天然无状态依赖；`project_id` 仅用于护照文献池接地，可传空串） | LLM |
| 7 模式完整性检查 | `POST /api/v1/research-pipeline/standalone/integrity-check` | LLM；可选项目文献池 |
| 引用检查 | `POST /api/v1/research-pipeline/standalone/citation-check` | 确定性，无 LLM |
| 大纲生成 | `POST /api/v1/research-writing/standalone/outline`（见 §193 §九） | LLM；可选项目文献池 |
| 事实核查（fact-check） | `POST /api/v1/research-pipeline/standalone/fact-check` | LLM；可选项目文献池（papers + claims + 全文） |

- **standalone integrity-check**：不要求流水线已初始化（不调用 `_require_state`），不写
  checkpoint / 产物链。body `{paper_content, stage?, project_id?, ground_with_passport?}`；
  空稿 400；LLM 不可用 503 fail-fast；`project_id` 给定时用其最新护照文献池做引用接地。
  **路由必须注册在 `/{project_id}/...` 之前**——`/standalone/integrity-check` 与
  `/{project_id}/integrity-check` 形状相同，FastAPI 按注册顺序匹配。
- **standalone citation-check**：`references.check_draft_citations`（§193 §九）对
  body `{draft, project_id?, style?}` 做确定性引用检查：有文献池（`passport_corpus`）→
  `cited_keys / unknown_keys / uncited_keys / references`；无池 → 仅扫描 `[cite:*]`
  （`checked=false`）。空稿 / 非法 style 400。
- **standalone fact-check（2026-12-17）**：`fact_check.run_fact_check`——`extract_claims`
  确定性切句（跳过标题、剥列表前缀、去重、最短 8 字、封顶 20 条；英文下保护小数/缩写
  `e.g.`/`et al.`/URL，不误切）→ 每条 claim 先过**相关性门槛**（与 papers/claims 单元
  有非停用词交集，全文命中视为相关；零交集 → 无证据不调 LLM）再用
  `build_grounding_block`（claims 保障 + 摘要相关性 + 全文命中：`passport_root` +
  `fulltext_retriever.aretrieve`）组装证据 → LLM 严格 JSON 返回
  `{verdict, basis, correction, sources}`；verdict ∈ `supported / partially_supported /
  unsupported / unverifiable`；sources 过滤为文献池 paper_key；LLM 异常
  `unverifiable` + `llm_error:`；解析失败（含单行代码围栏）`parse_error:`。
  body `{draft, project_id?, max_claims?}`；空稿 / max_claims 越界 400；LLM 不可用 503。
- **对话工具**：`research_pipeline` 新增 5 个 action：`integrity_check` / `citation_check` /
  `peer_review` / `outline` / `fact_check`（不要求流水线已初始化，文献池取项目最新护照，
  缺失 fail-open；同步 `execute` 内 `asyncio.run` 桥接；LLM 经注入的 `llm_getter`，缺省
  `build_llm_client_from_settings`；LLM 缺失 → `llm_unavailable`）。
- **前端**：`/research?tool=review|integrity|citation|outline|fact-check[&project=<id>]`
  渲染 `StandaloneToolPage`（页签 + 项目文献池选择 + 各工具页；不读写流水线 store）。
  入口：ProjectPicker「单环节工具」四按钮、工作区工具栏「单环节工具」（带当前项目预选）；
  `fact-check` 页签 2026-12-17 追加（`FactCheckTool`：汇总 + 逐条 claim 判定/依据/
  修正建议/来源）。
  `ReviewStage` 的报告展示抽为 `ReviewReportView` 供单环节审稿复用。
  4 个新 IPC（`research_pipeline_standalone_integrity_check` /
  `research_pipeline_standalone_citation_check` / `research_writing_standalone_outline` /
  `research_pipeline_standalone_fact_check`）。
- 测试：`test_standalone_router.py`（10 例）、`test_standalone_fact_check.py`（4 例）、
  `test_research_pipeline_tool.py` 新增 9 例、`test_standalone_outline_router.py`（8 例，
  见 §193）；前端 `StandaloneToolPage.test.tsx`（12 例）+ `ResearchWorkspace.test.tsx`
  新增 3 例。

## 十、规划大纲持久化（2026-12-18）

规划阶段章节大纲（`[{id, title, level}]`）此前仅存前端 Zustand 本地态，刷新/重开项目即丢失；
现按项目持久化到 SQLite 表 `research_pipeline_outlines`（`outline_store.py`）：

- `normalize_outline_items(raw)`（纯函数）：0–100 项；每项 `{id?, title, level}`——title strip 后
  非空且 ≤200 字；level 必须为 int（非 bool）且 ∈ {1,2,3}；缺 id 或空白 id 自动生成 uuid4 hex，
  显式 id 须为 str 且 ≤128 字符；重复 id 保留首个；非法（含条目形状/类型错误）抛 `ValueError`
  （路由 400；顶层 `items` 缺失或非数组由 Pydantic 422）。
- `PlanningOutlineRepository`（SQLite，幂等建表 / `INSERT OR REPLACE` / 损坏 JSON 与
  「合法 JSON 但条目形状损坏」读侧清洗：全部损坏 → 按无记录，混合则保留合法条目）
  与 `MemoryPlanningOutlineStore`（测试用）；`create_research_pipeline_router` 增
  `outline_store` / `outline_store_factory`（缺省工厂惰性走 `get_database()`）。
- 端点 `GET/PUT /api/v1/research-pipeline/{project_id}/planning-outline`（子路由
  `outline_router.py`，架构棘轮；返回 `{project_id, items, updated_at}`）。
- 前端 `researchWorkspaceStore`：`openProject` 期间保持 `loading` 直至大纲装载完成（fail-open，
  仅当前项目写入；装载结果按本地编辑版本号丢弃过期回包）；`addOutlineItem / updateOutlineItem /
  removeOutlineItem / moveOutlineItem` 变更后按项目防抖 300ms `PUT`（连续编辑合并一次；切换
  项目不丢其他项目的待发保存，`openProject` / `closeWorkspace` 前先 flush），失败写 `error`
  （后续保存成功清除）不阻塞本地编辑；2 个新 IPC
  （`research_pipeline_get_planning_outline` / `research_pipeline_save_planning_outline`，
  manifest 539 条；save 路由缺失 `items` 时不补默认值，避免静默清空）。
- 测试：`test_planning_outline.py`（normalize 校验 / 内存与 SQLite 仓储 / 跨实例持久化 /
  损坏 JSON / GET 空态 / PUT 往返与 400/422 校验）；前端 `researchWorkspaceStore.test.ts`
  （恢复大纲 / 防抖合并保存 / 保存失败写 error / 无项目不保存）与 `PlanningStage.test.tsx` mock。

## 十一、过程记录（Process Record，2026-12-18）

对标评估 P2-7 / ARS Stage 6 Process Summary（Paper Creation Process Record + AI
Self-Reflection）。**设计取舍**：不新增第 10 个状态机阶段（保持 9 阶段状态机、前端门禁与
护照/产物链合同稳定），以定稿阶段可生成的「过程记录」交付物落地同一能力。

- `backend/research_pipeline/process_record.py`（纯函数为主，不直接访问 DB）：
  - `build_process_record(state, artifacts)`：由持久化的 `research_pipelines` /
    `research_pipeline_checkpoints` 与产物链 `research_pipeline_artifacts` 确定性拼装
    `{project_id, generated_at, pipeline, stages, timeline, artifacts, statistics, reflection}`；
    - `stages`：按 `PIPELINE_STAGE_ORDER` 列出出现的阶段（checkpoint 列表 + artifact_count）；
    - `timeline`：checkpoint 创建/确认/跳过 + 产物登记事件按时间升序（≤200：超限保留头 66 +
      尾 133 + 一条 `truncated` 占位事件）；
    - `artifacts`：按 `created_at` 升序（产物仓储按最新在前返回，记录内统一时序），明细仅保留
      最近 200 条（`artifacts_total` 与 `artifact_counts` 仍覆盖全部）；
    - `statistics`：`stages_visited / checkpoints_total|confirmed|skipped|pending /
      rework_checkpoints（同阶段额外 checkpoint = 返工）/ skips[] / revision_round /
      review_reports / review_decisions[]（按时间升序、最近 ≤20 条；取自
      review_report artifact.metadata.decision）/ integrity_reports / artifact_counts /
      artifacts_total`。
  - `render_process_record_markdown(record)`：五节 Markdown（阶段过程日志 / 修订与审稿轨迹 /
    产物链 / 时间线 / AI 自省摘要；reflection=null 时写「（尚未生成 AI 自省摘要）」）。
  - `generate_reflection(llm_call, record)`：LLM 严格 JSON（容忍 ```json 围栏）——
    `{behavior_summary, what_ai_did_well, what_ai_got_wrong, suggestions}`；硬约束
    「只依据给定事实、不得编造、无记录写无记录」；prompt 事实 JSON 在 4000 字符预算内
    按条目边界裁剪（始终合法 JSON，带 `truncated` 标记）；`parse_reflection` 校验非空
    behavior_summary、列表 ≤8 条 / 每条 ≤300 字符，非法形状抛 `ReflectionParseError`。
- 端点（`process_record_router.py` 子路由，架构棘轮）：`GET /{project_id}/process-record`
  → 确定性记录（reflection=null）+ `markdown`；`POST /{project_id}/process-record`
  `{with_reflection?: true}`（空 body 视为 true）→ 为 true 时调 LLM 生成自省摘要
  （无 LLM 503 / 解析失败 422 / LLM 调用失败 502）；流水线未初始化 404。
- `handoff.py`：FINALIZE 允许 kind 追加 `process_record`（前端生成含自省摘要的记录后登记
  产物 `finalize/process_record`，同一面板上下文只登记一次，登记失败不影响展示）。
- 前端：`researchPipelineApi.getProcessRecord / generateProcessRecord` + 2 IPC（manifest 541）；
  `ProcessRecordPanel`（挂 `FinalizeStage`，不依赖稿件是否存在；项目切换 / 流水线重置
  会重置面板；加载失败清空旧记录）：「生成过程记录」→ Markdown 预览 + 「下载 .md」，
  「生成 AI 自省摘要」→ 更新预览并登记产物。
- 测试：`test_process_record.py`（构建统计/时间线、Markdown 五节、parse 边界、fake LLM 生成、
  GET/POST、404/503/422/502、handoff kind）；`FinalizeStage.test.tsx` 新增 1 例。

## 十二、后续（不在本轮）

- 阶段产物链与护照贯穿（project_id ↔ passport 绑定、handoff 合同）
- literature 内核 HTTP API 与 UI 文献阶段接管
- 分节写作 + 引用强制 + 汇编

## 十三、对标优化 P0：claim 级引用审计（fact-check 升级）

> 2026-12-20（对标 ARS claim audit defect_stage / finalizer / uncited assertions / 分层采样，M1 批次）

- `parse_fact_verdict` 增 `defect_stage`（source_description / metadata / citation_anchor /
  synthesis_overclaim / negative_constraint_violation / not_applicable）与 `retrieval_method`
  （not_attempted / not_found / failed / evidence_found），非法枚举回落默认值（向后兼容）。
- `classify_claim_audit(item)` 确定性分级：unsupported + negative_constraint_violation →
  high `negative_constraint_violation`；unsupported + 四类缺陷 → high `claim_not_supported`；
  unverifiable + not_found 且 claim 带 `[cite:key]` → high `fabricated_reference`；
  partially_supported → low `partial_support`；其余 unverifiable → low/medium。
  high ⇒ `blocks_export=True`（供 FINALIZE 门禁消费，当前以 advisory 暴露）。
- `scan_uncited_assertions(draft)`：实证动词（showed/demonstrated/proved/confirmed/
  observed/found/revealed + 表明/显示/证明/证实/发现）无 `[cite:key]` → advisory 列表。
- `select_claims_for_audit(draft, max_claims)` 分层采样（默认）：高影响 claim
  （数值/引用标记/因果或证明类动词）全取 + 其余等距桶哨兵补足；`sampling="head"` 保留旧行为。
  `run_fact_check` 结果保持稿件文档顺序（采样只决定「选哪些」）。
- `run_fact_check` 结果项增 `defect_stage/retrieval_method/severity/warn_kind`，
  顶层增 `audit: {high_warn_count, blocks_export, findings, uncited_assertions}`；
  单环节 fact-check DTO 透传（`FactCheckAuditDTO`）。
- 评测：benchmark 新类 `claim_audit`（5 例）。

## 十四、灵活性 P1：max_revision_rounds 可配 + 向前跳转 + 阶段性收尾 + 入口建议（2026-12-27）

- **修订上限可配**：`PipelineState.max_revision_rounds`（1–5，默认 `MAX_REVISION_ROUNDS`=2；
  `MIN_REVISION_ROUNDS` / `MAX_REVISION_ROUNDS_CEILING` 在 `pipeline_state_machine.py`）；
  `POST /init`、`/reset` 增 `max_revision_rounds` 参数（越界 400）；`validate_transition`
  的 REVISION→REVIEW 判定改用该上限；SQLite 列 `research_pipelines.max_revision_rounds`
  （新库 DDL + 旧库 `PRAGMA table_info`→`ALTER TABLE ... DEFAULT 2` 幂等迁移）；
  `PipelineStateDTO.max_revision_rounds` 下发；护照快照 `_state_from_snapshot` 同步恢复。
- **向前跳转 `jump_to_stage`**（`POST /{project_id}/jump {target_stage, reason?}`）：
  仅向前（target≤current → 409，回退用 reopen）；**强制阶段钳制**（对齐 ARS「mid-entry
  cannot skip」）——current 与 target 之间（不含两端）出现 MANDATORY 阶段时，落点为最早的
  强制阶段；当前阶段 PENDING 且属强制 → 409（先确认），非强制 PENDING 与中间跳过的非强制
  阶段记为 SKIPPED（note=reason 或缺省「向前跳转跳过」）；落点 PENDING；status=ACTIVE。
- **阶段性收尾 `complete_pipeline`**（`POST /{project_id}/complete`）：任意阶段置
  COMPLETED（幂等；reopen 当前阶段可重新激活）；未初始化 404。
- **入口建议**（`GET /{project_id}/entry-suggestion`，未初始化也可调用）：纯函数
  `entry_suggestion.build_entry_suggestion` + 探测（产物 kinds / 规划大纲条目数 / 最新护照
  papers 数 / 写作会话状态（`WritingSessionRepository.list_sessions_by_workspace_id`）），
  探测全部 fail-open。推荐规则（从后往前）：review_report→revision；draft 产物或写作会话
  assembled→pre_integrity；写作会话 outlined·writing 或规划大纲→writing；文献池→planning；
  rq_brief→literature；否则 ideation；已初始化→当前阶段。gaps：推荐≥writing 且无文献池
  → `missing_literature_pool`；推荐≥pre_integrity 且无稿件 → `missing_draft`。
- 架构：状态 DTO 抽到 `state_dto.py`；新端点进 `flex_router.py` 子路由（主 router 保持
  <800 行）；对话工具新 action `jump`/`complete`/`entry_suggestion`（实现外移到
  `backend/tools/research_pipeline_actions.py`，outline 单环节 action 一并外移，主工具回到
  800 行棘轮内）。

## 十五、灵活性 P2：信任模式自适应 checkpoint（auto_advance）（2026-12-27）

- **状态字段**：`PipelineState.auto_advance: bool = False`、`auto_advance_streak: int = 0`
  （SQLite 两列 `auto_advance`/`auto_advance_streak INTEGER NOT NULL DEFAULT 0`，旧库经
  `_ensure_columns`（PRAGMA+ALTER）幂等迁移；`PipelineStateDTO` 同步下发）。
- **语义**（`checkpoints.advance_pipeline`）：当前 checkpoint PENDING 且
  `auto_advance && 当前阶段非 MANDATORY && streak < AUTO_ADVANCE_AWARENESS_GUARD(4)` →
  自动确认（CONFIRMED，`user_decision` 记 `"auto"` provenance），`streak+1`；
  `streak >= 4` → `CheckpointError("连续自动推进已达 4 次，请再次显式确认…")`
  （ARS awareness guard：连续自动推进后插回一次显式确认）。
  **MANDATORY 三阶段（pre_integrity/review/post_integrity）永远显式确认**，信任模式不覆盖。
- 显式 `confirm_stage_checkpoint` / `skip_stage_checkpoint` 成功即清零 streak；
  信任模式下 `skip` 空理由允许（note 默认「信任模式跳过」），非信任模式仍拒绝。
- `set_auto_advance(state, enabled)`（切换清零 streak）；`init_pipeline` 增
  `auto_advance` 参数；`reopen_stage`/`jump_to_stage` 保留 flag、streak 归零；
  `/reset` 保留既有 `auto_advance`（streak 归零）。
- 端点：`POST /{project_id}/auto-advance {enabled}`（flex 子路由；未初始化 404）；
  前端 StageGateBar 空理由跳过在信任模式下可达（placeholder 提示可留空）；
  护照快照序列化 `auto_advance`（`_state_from_snapshot` 恢复、streak 归 0；`_states_match` 比较）；
  对话工具 `reset` 与 REST `/reset` 一致保留 `max_revision_rounds` / `auto_advance`。
- 过程记录：`statistics` 增 `max_revision_rounds`、`auto_advance`。

## 十六、相关文档

- [§186 科研流水线证据闭环](./186-research-pipeline-evidence-loop.md) — claim 分级 / passport v2 / 写作桥接
- [§182 文献调研流水线内核](./182-literature-pipeline-kernel.md) — 文献侧确定性编排与契约
- `docs/plans/2026-12-18_process-record.md` — 过程记录实施计划
