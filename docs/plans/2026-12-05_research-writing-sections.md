# 科研流水线 P0-4：分节写作 + 引用强制 + 汇编

> 2026-12-05 · feat/research-writing-sections
> 前序：P0-1（§190 状态机）、P0-2（§191 文献 API）、P0-3（§192 产物链/护照绑定）
> 现状：research_writing 已有模板/大纲/SectionState/writing_sections 骨架，
> 但无分节生成、引用强制、汇编与 draft 持久化；前端写作阶段仍是本地草稿。

---

## 背景与目标

写作阶段是 P0 系列最后一段"假实现"：前端 WritingStage 是本地 Zustand 草稿，
刷新即丢；后端 writing_sections 表存在但没有任何写入路径；大纲确认后没有
"逐节写作 → 汇编成稿"的闭环。

本 PR 补齐：

- **T1**：`section_writer.py` —— 分节生成（prompt 只允许 plan.source_keys 中的
  引用、目标字数、guidance），确定性引用核验（`[cite:key]` 提取、未知 key、
  min_sources 校验）写入 SectionState.verification。
- **T2**：`assembler.py` —— 仅当全部章节已确认时，按大纲顺序汇编为 `# 标题` +
  `## 章节` 的 Markdown 草稿；缺章时明确报错。
- **T3**：会话 `draft` 持久化（writing_sessions 加列，含旧库安全迁移）。
- **T4**：REST —— list sessions / generate / save / confirm / assemble 五个新端点。
- **T5**：前端 —— `researchWritingApi` + IPC；WritingStage 升级为分节工作台
  （能力探测：后端不可用 → 回退本地编辑器，保证 win7 不受影响）。
- **T6**：测试 + 文档 §193。

### 非目标

- LLM 步骤 auto-executor（文献侧同样留后续）
- 写作与文献 claim 的逐句对齐审计
- win7 的 research_writing 模块同步（win7 无该模块；前端探测失败自动回退）

---

## 技术方案

### 1. 分节生成（`backend/research_writing/section_writer.py`）

- `CITATION_RE = r"\[cite:([A-Za-z0-9_-]+)\]"`；`extract_citation_keys(text)` 有序去重。
- `verify_section_citations(text, allowed_keys, requires_citations, min_sources)`：
  - `citation_keys`：文中出现的 key；
  - `unknown_keys`：不在 allowed_keys 中的 key（含幻觉引用）；
  - `min_sources_ok`：`requires_citations` 时 distinct 合法 key ≥ min_sources；
  - `ok = not unknown_keys and min_sources_ok`。
- `SectionWriter(llm).generate(brief, plan, template_section, papers, claims) -> SectionDraft`
  - prompt 约束：仅可引用 `plan.source_keys`；输出正文（Markdown）、不写参考文献列表；
  - 返回 content + word_count + verification（含 allowed/unknown/ok）。

### 2. 汇编（`backend/research_writing/assembler.py`）

- `assemble_draft(session) -> str`：outline 必需；按 order 排序；所有 section 必须
  REVIEWED/FINAL，否则 `AssemblerError(missing=[...])`；
- 输出 `# {session.title}` + 每节 `## {section.title}` + content。

### 3. 存储

- `writing_sessions` 增加 `draft TEXT NOT NULL DEFAULT ''`（PRAGMA table_info 检测后
  ALTER，幂等）；`update_session`/`_row_to_session` 带上 draft。
- `WritingSession` 增加 `draft: str = ""`。
- 新方法：`upsert_section`（INSERT OR REPLACE）、`list_sessions_by_workspace(workspace_path)`。
- 大纲确认时物化章节行（PENDING, position=order）。

### 4. REST（`/api/v1/research-writing`）

| 端点 | 说明 |
|---|---|
| `GET /sessions?workspace_path=` | 列出该工作区的会话（按 updated_at 倒序） |
| `POST /sessions/{id}/sections/{sid}/generate` | 生成分节（需 WRITING 状态 + template） |
| `PUT /sessions/{id}/sections/{sid}` | 保存用户编辑内容并重算核验 |
| `POST /sessions/{id}/sections/{sid}/confirm` | 核验通过（无 unknown、min_sources）→ REVIEWED；否则 422 带 findings |
| `POST /sessions/{id}/assemble` | 全节确认 → 汇编 draft + 状态 ASSEMBLED |

DTO 增加 `draft` 字段。`create_writing_router` 增加 `section_writer_factory`（缺失 → 503）。

### 5. 前端

- `src/shared/api/researchWritingApi.ts` + `electron/commandRoutes/research_writing.ts`
  （9 个命令）+ manifest 重生成。
- `WritingStage`：
  - 启动探测 `listTemplates()`；失败（win7 / 后端缺失）→ 回退现有本地草稿编辑器（带提示）。
  - 能力可用时：解析 workspace → 查找/创建会话（创建需 ideation session id
    `useIdeationStore.sessionId` + 产物链中的 passport 路径）；大纲生成/确认；
    分节列表（生成/编辑/确认，展示引用核验徽标）；「汇编成稿」→ 预览 draft。
  - StageGateBar：`status === 'assembled'` 才允许推进（可跳过）。
- 测试：`researchWritingApi` mock；WritingStage 能力探测回退 + 分节流程关键路径。

### 6. 测试与验证

- 后端：section_writer（引文提取/未知引用/min_sources）、assembler（顺序/缺章拒绝）、
  store draft 迁移与 section 写入、router 全流程（mock writer）。
- 前端：WritingStage 回退模式 + 分节模式（mock API）。
- 文档：`docs/technical/193-research-writing-sections.md` + README。

---

## 实施步骤

### Task 1：models/store（draft + sections）
- [x] WritingSession.draft；ALTER 迁移；update_session/_row_to_session；
      upsert_section；list_sessions_by_workspace；确认大纲物化章节。

### Task 2：section_writer + assembler
- [x] `section_writer.py`、`assembler.py`、prompts 扩展；单元测试。

### Task 3：router 端点 + main.py 注入
- [x] 五个端点 + DTO draft + writer 工厂；路由测试。

### Task 4：前端 API/IPC/WritingStage
- [x] researchWritingApi + IPC + manifest；WritingStage 双模式；测试。

### Task 5：文档与验证
- [x] §193 + README；全套 pytest/ruff/py38；vitest/tsc/eslint/prettier/manifest/architecture。

---

## 风险

| 风险 | 应对 |
|---|---|
| win7 无 research_writing 后端 | 前端能力探测失败 → 回退本地编辑器 |
| 旧库无 draft 列 | PRAGMA 检测 + ALTER 幂等 |
| 引用幻觉 | 确定性核验 + confirm 门禁（unknown → 422） |
| 大纲章节与模板不一致 | 生成/汇编要求 template_id + outline 存在，否则 409 |
