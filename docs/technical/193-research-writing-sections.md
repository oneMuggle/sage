# 分节写作与引用强制（P0-4）

> 2026-12-05 新增。把写作阶段从「本地草稿」升级为**分节写作 → 引用核验 → 汇编成稿**的闭环：
> SectionWriter 按大纲章节生成带 `[cite:key]` 的正文，确定性核验未知引用与 min_sources，
> 全部章节确认后汇编为 Markdown 草稿并持久化；前端写作阶段双模式（后端工作台 / 本地回退）。
> 计划：`docs/plans/2026-12-05_research-writing-sections.md`（已完成）。

## 一、分节生成（`backend/research_writing/section_writer.py`）

- 引用格式固定 `[cite:paper_key]`；`extract_citation_keys` 有序去重。
- `verify_section_citations(text, allowed_keys, requires_citations, min_sources)`：
  产出 `citation_keys / unknown_keys / valid_keys / min_sources_ok / ok`；
  `ok = 无 unknown 且 min_sources 满足`（`requires_citations=false` 时不要求数量）。
- `SectionWriter(llm).generate(brief, plan, template_section, papers, claims)`：
  prompt 只提供 `plan.source_keys` 白名单内的文献卡片 + claims 摘要，
  要求章节正文（Markdown）、禁止参考文献列表与编造引用；
  核验由代码完成，不依赖 LLM 自评。

## 二、汇编（`backend/research_writing/assembler.py`）

- `assemble_draft(session)`：按 outline order 输出 `# 标题` + `## 章标题` + 正文；
- 全部章节必须 REVIEWED/FINAL，否则 `AssemblerError(missing=[...])`（HTTP 409）。

## 三、存储

- `writing_sessions` 增加 `draft TEXT NOT NULL DEFAULT ''`（PRAGMA 检测 + ALTER 幂等迁移）。
- `WritingSession.draft`；`update_session` / `_row_to_session` 读写该列。
- 新仓储方法：`upsert_section`（生成/编辑/确认共用）、`ensure_section_rows`（大纲确认时
  物化 PENDING 行，INSERT OR IGNORE 保留已有进度）、`list_sessions_by_workspace`。

## 四、REST（`/api/v1/research-writing`）

| 端点 | 说明 |
|---|---|
| `GET /sessions?workspace_path=` | 列出工作区会话（updated_at 倒序） |
| `POST /sessions/{id}/sections/{sid}/generate` | 分节生成（需 writing 状态 + template；writer 缺失 → 503） |
| `PUT /sessions/{id}/sections/{sid}` | 保存用户编辑并重算核验（状态回 drafted） |
| `POST /sessions/{id}/sections/{sid}/confirm` | 核验通过 → reviewed；否则 422（detail.findings） |
| `POST /sessions/{id}/assemble` | 全节确认 → 写入 draft + 状态 assembled |

DTO 增加 `draft` 字段；`create_writing_router` 增加 `section_writer_factory`。

## 五、前端

- `researchWritingApi`（10 IPC）+ `electron/commandRoutes/research_writing.ts` + manifest。
- `WritingStage`：启动探测 `listTemplates()`——
  - 失败（win7 无 research_writing 后端 / 未部署）→ **回退本地 MkEditor**（原本地草稿功能）。
  - 成功 → `WritingWorkspace`：创建会话（需构思 RQ Brief + 产物链中的护照路径）、
    生成/确认大纲、逐节 AI 生成/编辑/保存/确认（引用核验徽标；未通过不可确认）、
    全部确认后「汇编成稿」并预览 draft。
- StageGateBar：后端模式下 session 为 `assembled` 才允许推进（可跳过）。

## 六、测试

- 后端：`test_section_writer.py`（引用提取/未知 key/min_sources/生成）、
  `test_assembler.py`（顺序/缺章/无大纲）、`test_section_router.py`（全流程 + 422/409）、
  store draft 迁移（由既有 store 测试覆盖）。
- 前端：`WritingStage.test.tsx`（能力探测回退、分节确认、创建入口）。
- 本轮回归：research_writing + IPC contract 合计 74 passed；前端 workspace 套件 60 passed。

## 七、定稿导出：参考文献 + 引文格式 + DOCX（2026-12-14）

**后端**

- `references.py`（纯函数）：`format_draft_with_references(draft, papers, style)`——
  APA / IEEE 两种样式；连续 `[cite:a] [cite:b]` 合并为一组；未知 key 保持原样并收集进
  `unknown_keys`；文末 `## References`（APA 按首作者字母序、IEEE 按首次出现编号）。
  文献池 `authors` 为自由字符串，采用「原样拼接 + 姓氏启发式」的确定性简化。
- `docx_export.py`（纯函数）：`render_docx(markdown) -> bytes`——本体系 Markdown 子集
  （标题/段落/粗斜体）→ python-docx；字体 Times New Roman + SimSun（eastAsia）。
- `POST /api/v1/research-writing/sessions/{id}/export`：body
  `{style: apa|ieee, format: docx|markdown}` → `{filename, mime, content_base64,
  style, format, reference_count, unknown_keys}`；未汇编 → 409；非法样式/格式 → 400；
  文献池经既有 `_section_inputs` 装载护照。`assemble` 输出保持含 `[cite:key]` 的原始稿不变。

**前端**

- `researchWritingApi.exportSession` + `downloadBase64File`（第 11 个 IPC：
  `research_writing_export_session`，manifest 520 条）。
- `FinalizeStage`：探测最新已汇编会话；引文样式切换（APA/IEEE）；导出 Word / Markdown
  （后端格式化 + 参考文献）；PDF 打印优先使用格式化 Markdown；未知引用提示；
  无后端会话时回退本地草稿模式（Markdown 下载 + 打印，DOCX 不可用）。
- `WritingWorkspace`：加载已汇编会话（store 稿为空时）与「汇编成稿」成功时把
  `session.draft` 同步进 `researchWorkspaceStore.draft`（修复下游完整性/审稿/修订/定稿
  读到空稿的交接缺口）。

**测试**：`test_references.py`（13 例）、`test_export_router.py`（7 例，含 DOCX 读回与
粗斜体）、`FinalizeStage.test.tsx`（7 例）、`WritingStage.test.tsx` 新增 2 例草稿同步。

## 八、导入已有稿件（2026-12-15）

- 后端 `POST /api/v1/research-writing/sessions/import`：`{workspace_path, workspace_id?,
  title?, draft, passport_dir?}` → 创建 `assembled` 写作会话（无大纲/分节；title 缺省取
  首个 `# 标题` 或首行 60 字符/「导入稿件」）；空 draft / 空 workspace_path → 400。
- export 文献池加载改 fail-open：`_export_papers(session)` 直读 `load_passport`
  （无护照/装载失败 → `()`，References 为空、未知 key 进 `unknown_keys`），
  导入稿无护照也能导出。
- 前端 `DraftImportDialog`（粘贴 + .md/.txt 文件读取）：`listTemplates()` 探测后端——
  可用则 `importDraft` 持久化会话（第 12 个 IPC `research_writing_import_draft`，
  manifest 521 条），不可用则只写 `store.draft`；入口：写作阶段头部、
  完整性检查空稿提示、模拟审稿空稿提示。
- 测试：`test_export_router.py` 新增 5 例（导入/派生标题/空稿 400/无护照导出/带护照导出）；
  前端 `DraftImportDialog.test.tsx` 4 例 + store/ResearchWorkspace/阶段入口新增用例。

## 九、单环节引用检查与大纲生成（2026-12-15）

- `references.check_draft_citations(draft, papers, style)`（纯函数）：有文献池 → 复用
  `format_draft_with_references` 得 `cited_keys / unknown_keys / references`，`uncited_keys`
  = 池内未引 key；无池 → `checked=False` 仅扫描 `CITATION_RE` 去重首次出现序；
  非法样式抛 `ValueError`。
- `POST /api/v1/research-writing/standalone/outline`（`standalone_router.py`，以子路由挂载
  到 `create_writing_router`——主 router 已接近 800 行棘轮上限）：body
  `{research_question, template_id?, project_id?}` → `{title, template_id, paper_count,
  sections, rejected_keys}`。用最小 `RQBrief(research_question=..., user_intent=
  "exploratory")` + 临时 `WritingSession` 直接调 `OutlineArchitect`；显式模板校验 400；
  缺省走 `select_template`；LLM 非法 JSON → 422。
- 文献池 provider：`standalone_papers_provider` 可注入（测试）；缺省
  `_default_papers_provider` 走产物链最新护照（`passport_root` → `papers.jsonl` /
  `claims.jsonl` / `outline.json`），装载失败 fail-open 按空池继续。
- 前端 `researchWritingApi.standaloneOutline`（第 3 个新 IPC：
  `research_writing_standalone_outline`，manifest 526 条）；界面见 §190 §九。
- 测试：`test_references.py` 新增 6 例 `check_draft_citations`；
  `test_standalone_outline_router.py` 8 例（显式模板 + 文献池 source_keys 强校验 /
  自动选模板 / 400 / 无项目空池 / provider 失败 fail-open / 422 / 503）。

## 十、相关文档

- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
- [§191 文献调研 HTTP API 与科研工作区接管](./191-literature-http-api.md)
- [§192 科研流水线阶段产物链与护照贯穿](./192-research-pipeline-artifact-chain.md)
