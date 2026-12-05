# 科研流水线 P0-3：阶段产物链 + 护照贯穿

> 2026-12-05 · feat/research-pipeline-artifacts
> 前序：P0-1 推进闭环（§190）、P0-2 文献 HTTP API + UI 接管（§191）
> 审计依据：research_pipeline 不保存阶段产物；research_writing_links 只写不读；
> 护照按 mtime 选取会绑错项目；写作上下文未消费 claims/evidence。

---

## 背景与目标

9 阶段流水线已可推进、文献 run 已可在 UI 内管理，但**阶段之间没有产物链**：
构思的 RQ Brief、文献 run/护照、审稿报告、完整性结果都散落在各自子系统，
无法从项目维度回看"这一步产出了什么"；`research_project` 绑写作会话时按
mtime 取 workspace 下最新的护照，多项目时会绑错；写作大纲提示词只消费
论文卡片，不消费 claims/证据状态。

本 PR 建立**产物链（handoff 合同）**并修复护照绑定：

- **T1**：`research_pipeline/handoff.py` —— 阶段 → 允许产物 kind 的白名单。
- **T2**：`research_pipeline/artifacts.py` —— `research_pipeline_artifacts` 表 +
  仓储/内存双实现；`POST/GET /{project_id}/artifacts`。
- **T3**：护照显式绑定 —— `research_project_passports` 表 +
  `POST/GET /api/v1/research-projects/{id}/passport`；写作会话绑定时**优先使用
  显式绑定的护照**，legacy mtime 解析仅作回退并落库。
- **T4**：写作输入加深 —— `PassportBundle` 增加 claims；大纲提示词注入
  claim 摘要（verdict + 文本截断）。
- **T5**：前端接线 —— 构思/文献/审稿/完整性 4 个阶段在产物生成时记录 artifact；
  SourcePanel 增加「产物链」区块。
- **T6**：测试 + 文档 §192。

### 非目标（后续）

- 写作阶段草稿持久化与分节写作（P0-4）
- LLM 步骤 auto-executor
- claim 跳转定位 / PDF 全文解析

---

## 技术方案

### 1. Handoff 合同（`backend/research_pipeline/handoff.py`）

```python
HANDOFF_KINDS = {
    "ideation": frozenset({"rq_brief"}),
    "literature": frozenset({"literature_run", "passport"}),
    "planning": frozenset({"outline"}),
    "writing": frozenset({"draft"}),
    "pre_integrity": frozenset({"integrity_report"}),
    "review": frozenset({"review_report"}),
    "revision": frozenset({"revision_delta"}),
    "post_integrity": frozenset({"integrity_report"}),
    "finalize": frozenset({"export"}),
}
validate_stage_kind(stage, kind) -> PipelineStage  # 非法 → ValueError
```

### 2. Artifact 仓储（`backend/research_pipeline/artifacts.py`）

表 `research_pipeline_artifacts`：
`id`(uuid PK) / `project_id` / `stage` / `kind` / `path`(nullable) / `sha256`(nullable) /
`metadata_json` / `created_at`。索引 (project_id, stage)。

- `PipelineArtifactRepository(db)`：ensure_schema / record / list(project_id, stage?)
- `SqliteArtifactStore(repo)`：异步 save/list 外观（与 state store 同构）
- `MemoryArtifactStore`：测试默认。

REST：
- `POST /api/v1/research-pipeline/{project_id}/artifacts`
  body `{stage, kind, path?, sha256?, metadata?}` → 校验项目存在 + handoff 合法 → 返回记录。
- `GET /api/v1/research-pipeline/{project_id}/artifacts?stage=` → `{artifacts: [...]}`。

### 3. 护照显式绑定（research_project）

- 表 `research_project_passports`：`project_id`(PK) / `passport_dir` / `run_id` /
  `manifest_sha256` / `bound_at`。
- `POST /api/v1/research-projects/{id}/passport` body `{workspace_path, run_id}`：
  1. `workspace/.sage/literature_runs/<run_id>` 必须存在（run_id 正则 + 越界校验）；
  2. 护照目录 `export/passport/manifest.json` 必须已生成（否则 400 提示先导出）；
  3. `literature.passport.verify_passport` 校验哈希；记录 manifest sha256；
  4. `repo.bind_passport(...)`。
- `GET /{id}/passport` → 绑定或 null。
- `bind_writing_session_endpoint`：优先取绑定护照；无绑定则回退 `resolve_passport_dir`
  并把回退结果落库（避免下次再按 mtime 猜）。

### 4. 写作输入加深

- `PassportBundle` 增加 `claims: Tuple[Dict[str, Any], ...]`（读 passport 内 claims.jsonl）。
- `prompts.build_outline_generation_messages(..., claims=None)`：在文献卡片后追加
  「## 已核验 claims（供大纲要点参考）」——每条 `[verdict] 文本（截断 120 字）`，最多 20 条。
- `outline.py` 调用处透传 `bundle.claims`。

### 5. 前端

- `researchPipelineApi`：`recordArtifact` / `listArtifacts`；类型 `PipelineArtifactView`。
- IPC：`research_pipeline_record_artifact` / `research_pipeline_list_artifacts` + manifest。
- 阶段钩子（失败静默，不影响主流程）：
  - Ideation：brief 就绪 → `rq_brief`（metadata：问题/假设数/种子文献数；按问题哈希去重）。
  - Literature：生成护照成功 → `literature_run`（path=run_id）+ `passport`（path=zip||dir，metadata=counts）。
  - Review：审稿成功 → `review_report`（metadata：decision/findings/roadmap 数）。
  - Integrity：检查完成 → `integrity_report`（metadata：passed/failure/suspected，stage 区分预/终检）。
- SourcePanel：新增「产物链」区块（列出全部 artifact，显示 kind + 简短路径 + 阶段），
  在工作区打开/阶段推进后刷新。

### 6. 测试

- 后端：artifacts 仓储/路由/handoff 校验；护照绑定（构造临时 passport 目录 + manifest）；
  写作会话优先绑定护照；`load_passport` claims；prompt 包含 claims。
- 前端：LiteratureStage 护照生成后调用 recordArtifact；SourcePanel 渲染 artifact 列表。

---

## 实施步骤

### Task 1：handoff + artifacts（后端）
- [x] `handoff.py`、`artifacts.py`、router 端点、main.py 接线。
- [x] `tests/unit/test_research_pipeline_artifacts.py`。

### Task 2：护照绑定（research_project）
- [x] store 表 + 方法；router 端点；writing-session 优先绑定。
- [x] 测试（临时 workspace + 护照目录）。

### Task 3：写作输入 claims（research_writing）
- [x] `inputs.py` claims 字段；`prompts.py` 注入；`outline.py` 透传。
- [x] 测试更新。

### Task 4：前端 API/IPC/钩子/SourcePanel
- [x] `researchPipelineApi` + IPC + manifest；4 个阶段钩子；SourcePanel 产物链。
- [x] 测试：LiteratureStage 护照钩子、SourcePanel 渲染。

### Task 5：文档与验证
- [x] `docs/technical/192-research-pipeline-artifact-chain.md` + README。
- [x] pytest / ruff / py38；vitest / tsc / eslint / prettier / manifest / architecture。

---

## 风险

| 风险 | 应对 |
|---|---|
| 记录产物失败影响主流程 | 前端钩子 fire-and-forget + 静默失败；后端元数据为可选 |
| 护照绑定路径穿越 | run_id 正则 + resolve 越界校验 + verify_passport |
| 大纲提示词膨胀 | claims 最多 20 条、每条截断 120 字 |
| win7 同步 | py38 兼容；文档编号顺延 |
