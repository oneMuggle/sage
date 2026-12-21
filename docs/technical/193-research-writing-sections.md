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

## 十、写作增强：anti-leakage、风格校准、双语摘要（2026-12-17）

对标 ARS `academic-paper`（anti_leakage_protocol / style_calibration_protocol /
abstract_bilingual_agent）落地写作增强三件套；计划：`docs/plans/2026-12-17_writing-enhancements-p1-6.md`。

### 1. anti-leakage 材料缺口（`backend/research_writing/anti_leakage.py`）

- `MATERIAL_GAP_RE` 匹配 `[MATERIAL GAP]` / `[MATERIAL GAP: 缺口说明]`（大小写不敏感，
  冒号兼容全角）；`extract_material_gaps(text, max_gaps=20)` → `MaterialGap{note, snippet, paragraph}`。
- 分节写作系统提示（`SYSTEM_SECTION_WRITING`）新增材料隔离硬约束：事实性内容（主张、数据、
  引用、实验流程）只能来自给定材料（brief / 文献卡片 / 证据片段 / claims）；材料未覆盖的大纲
  要点写 `[MATERIAL GAP: 缺口说明]` 占位，不凭记忆补全；不得引入白名单外引用；方法节只描述
  材料记载内容。agentic writer 的 `AGENT_TOOL_GUIDANCE` 同步提示（工具探索仍无法覆盖 → 占位）。
- `check_writing_quality` 新增 advisory kind `material_gap`（见 §202）；`WritingSessionDTO`
  新增读时派生字段 `material_gaps`（扫描 `draft`，汇编稿 / 导入稿适用；分节写作期间看每节
  quality 的 `material_gap`）。
- 前端：章节卡质量提示标签「材料缺口」；汇编视图与定稿页展示未补齐缺口数量与摘录（纯提示，
  不阻塞确认/导出）。

### 2. 风格校准（`backend/research_writing/style_profile.py`）

- 纯函数 `build_style_profile(samples)`（1–5 篇，空 400）：确定性统计句长（均值/标准差）、
  每段句数、谨慎措辞 / 衔接词 / 引述动词 top-3（中英词表）；`StyleProfile.to_dict/from_dict`
  （读侧容错返回 None）；`format_style_guidance` 渲染优先级声明
  （学科规范（硬性）> 目标期刊惯例（强）> 个人风格（软性））+ 统计摘要。
- 端点（`enhancements_router.py` 子路由挂到 `create_writing_router`，主 router 防超 800 行棘轮）：
  `POST /api/v1/research-writing/sessions/{id}/style-profile` `{samples: [str]}` → 存
  `writing_sessions.style_profile_json`，返回会话 DTO；`DELETE .../style-profile` 清除。
- 注入：`build_section_writing_messages(..., style_profile=...)` 追加「风格校准（软性指引）」块；
  `generate_section` 把 `session.style_profile` 透传给单发 `SectionWriter` 与 agentic writer。
- 存储：`writing_sessions` 幂等 ALTER 增 `style_profile_json TEXT`。

### 3. 双语摘要（`backend/research_writing/bilingual_abstract.py`）

- `generate_bilingual_abstract(llm, draft, language_pair="zh-en")`：prompt 要求两版独立撰写
  （非逐字翻译）、结构对齐（背景/目的/方法/发现/意义）、摘要不含引用、中文 200-300 字 /
  英文 150-250 词、各 3-6 关键词；严格 JSON `{"zh":{"abstract","keywords"},"en":{...}}`；
  `parse_bilingual_abstract` 容忍 ```json 围栏、去重截断关键词（≤8），非法形状抛 ValueError；
  LLM/空响应/解析失败统一 RuntimeError（路由 422）。
- 端点：`POST /sessions/{id}/bilingual-abstract` `{language_pair?}`——需已汇编 draft（否则 409）、
  无 LLM 503、解析失败 422；结果存 `writing_sessions.bilingual_abstract_json`，返回会话 DTO。
  `POST /standalone/bilingual-abstract` `{draft, language_pair?}`——空稿 / 非法语言对 400、
  无 LLM 503、解析失败 422，不落库直接返回 `{language_pair, zh, en}`。
- 前端：`BilingualAbstractPanel`（WritingWorkspace 汇编视图 + FinalizeStage）+ 只读渲染
  `BilingualAbstractRenderer` + 单环节第 6 页签「双语摘要」（`/research?tool=bilingual-abstract`，
  `BilingualAbstractTool`）；4 个新 IPC（`research_writing_set_style_profile` /
  `research_writing_clear_style_profile` / `research_writing_bilingual_abstract` /
  `research_writing_standalone_bilingual_abstract`，manifest 536 条）。
- 会话 DTO 新增可选字段 `style_profile` / `bilingual_abstract` / `material_gaps`。

**测试**：后端 `test_anti_leakage.py` 7 + `test_style_profile.py` 8 + `test_bilingual_abstract.py` 9
+ `test_writing_enhancements_router.py` 8（风格校准读写/透传、材料缺口派生、双语摘要端点
400/404/409/422/503、单环节双语摘要、重新汇编摘要失效）+ quality/prompts/store 各新增；
前端 WritingStage / FinalizeStage / StandaloneToolPage 新增 4 例
（research-workspace + IPC contract 共 166 passed）。

## 十一、定稿演示文稿：汇报 PPT / 海报 PPT（2026-12-18）

对标评估 P2-7 后半（ResearchStudio Reel / nature-paper2ppt 方向的文本型演示文稿）：从已汇编
稿件一键生成 `.pptx`（原生可编辑，标题/要点/演讲者备注），复用 Office 侧
`backend/office/ppt.py` 的确定性 `generate_ppt`（python-pptx）。

- `backend/research_writing/presentation.py`（纯函数 + LLM 抽取）：
  - `normalize_presentation_kind(raw)`：`talk`（汇报 PPT）/ `poster`（海报 PPT 单页）；
  - `build_presentation_messages(draft, kind)`：系统提示硬约束——只依据稿件、不得编造数据、
    每页要点一句话、演讲者备注 1–3 句、严格 JSON；poster 要求 slides 恰好 1 页且 bullets 按
    分区名开头（研究问题：… / 方法：… / 结果：… / 结论：…）；
  - `parse_presentation_outline(raw, kind)` 严格 JSON（容忍 ```json 围栏）：title ≤200；
    slides 数量 talk 3–20 / poster 恰 1；每页 title ≤200、bullets ≤8 条每条 ≤200 字、
    notes ≤1500 字（截断）；非字符串要点忽略；poster 至少 1 条要点、talk 内容页（第 2 页起）
    每页至少 1 条要点（首页标题页允许空）；`PresentationParseError(ValueError)`；
  - `generate_presentation_outline(llm, draft, kind)`：非法 kind → `ValueError`；LLM 异常 /
    空响应 → `RuntimeError`，解析失败 → `PresentationParseError`；
  - `build_pptx_from_outline(outline, *, output_dir)`：talk 首页 `PptLayoutName.TITLE`、其余
    `TITLE_CONTENT`，poster 单页 `TITLE_CONTENT`（正文占位符承载分区要点）（`PptSlideSpec`），
    调 `generate_ppt(req, output_dir=...)` 写出；
  - `presentation_filename(title, kind)`：安全化标题（坏字符 / 控制字符清洗）+ `-slides` /
    `-poster` 后缀。
- 端点 `POST /api/v1/research-writing/sessions/{session_id}/presentation`（`enhancements_router.py`）：
  body `{kind?: "talk"}`；需已汇编 draft（409）、非法 kind 400、无 LLM 503、解析失败 422、
  LLM 调用失败 502、PPTX 构建失败 500；PPTX 构建经 `run_in_threadpool` 在线程池执行（不阻塞
  事件循环），临时目录生成后读 bytes 返回 base64 信封
  `{filename, mime, content_base64, slide_count, kind, title}`（不落工作区文件）。
- `backend/research_pipeline/handoff.py`：FINALIZE 允许 kind 追加 `presentation`；前端生成成功后
  登记产物 `finalize/presentation`（metadata `{kind, slide_count}`，登记失败不影响下载）。
- 前端：`researchWritingApi.generatePresentation(sessionId, kind)`（IPC
  `research_writing_generate_presentation`，manifest 542）；`FinalizeStage` 后端会话模式下
  新增「生成汇报 PPT（.pptx）」与「生成海报 PPT（单页 .pptx）」按钮，`downloadBase64File`
  落盘。
- 设计边界：不做 SVG / AI 绘图（ppt-master 的确定性 SVG→PPTX 链路保持不变）。
- 测试：`test_presentation.py` 10 例（prompt / 解析边界 / fake LLM / pptx 读回页数与要点 /
  文件名 / 路由 200/400/409/422/502/503/404 / handoff）；`FinalizeStage.test.tsx` 新增 2 例
  （汇报 + 海报下载/产物登记、失败提示）。

## 十二、定稿 AI 使用声明：venue 披露清单（2026-12-20）

对标评估 P2-7 剩余子项「AI 使用声明/期刊披露（15 venue 级别规则可裁剪为常用清单）」。参考项目
ARS disclosure mode 的轻量常用清单化：内置 15 个常见 venue 的披露政策（+ 通用模板，政策快照取自
ARS 政策数据库，投稿前请核对官网），**确定性渲染、不调 LLM**，并按本流水线实际发生的 AI 使用
记录填模板。

- `backend/research_writing/ai_disclosure.py`（纯函数 + 常量清单）：
  - `VENUE_PROFILES`（16 条 = 通用 + 15 venue）：`generic` / `iclr` / `neurips` /
    `acl`（含 EMNLP）/ `nature` / `science` / `ieee` / `elsevier`（含 The Lancet）/ `icmje` /
    `jama` / `bmj` / `nejm` / `plos` / `frontiers` / `zhhlzzs`（中华护理杂志社，中文）/
    `eyescience`（国际眼科杂志，中文）；每条含 key / 别名 / language / placement（建议放置位置）/
    required_elements（必需要素）/ authorship_rule / statement_template（占位符 `{tool}`
    `{uses}` `{sections}`）/ source_url / access_date / policy_note；
  - `normalize_venue(raw)`：key / 名称 / 别名大小写不敏感归一化（如 `the lancet` → `elsevier`、
    `EMNLP` → `acl`、`中华护理杂志社` → `zhhlzzs`）；未知 venue 抛 `ValueError`；
  - `collect_disclosure_uses(session, artifacts)`：从写作会话（`outline` / 分节有正文 → `drafting` /
    `bilingual_abstract` / `style_profile`）与流水线产物 kind（`literature_run` / `passport` →
    `literature_search`；`review_report` → `peer_review_simulation`；`revision_delta` →
    `revision_assistance`；`integrity_report` → `integrity_check`；`presentation` → `presentation`；
    `process_record` → `process_reflection`）派生使用类别；
  - `affected_sections(session)`：大纲节标题（上限 20）；为空时渲染「稿件正文」/ the manuscript；
  - `render_ai_disclosure(use_keys, sections, *, venue, tool_name=None)`：模板占位符全替换，
    中文 venue 用中文标签与 `DEFAULT_TOOL_NAME_ZH`，英文 venue 用 `DEFAULT_TOOL_NAME_EN`；
    返回 `{venue, venue_name, language, placement, statement, uses, required_elements,
    authorship_rule, policy_note, source_url, access_date}`；
  - `list_venue_options()`：venue 下拉选项（key / name / language / placement）。
- 端点（`disclosure_router.py` 子路由，由 `create_writing_router` 挂载防主 router 超 800 行）：
  - `GET /api/v1/research-writing/ai-disclosure/venues`；
  - `POST /api/v1/research-writing/sessions/{session_id}/ai-disclosure` body
    `{venue?: "generic", tool_name?}`；400 非法 venue / 404 未知会话 / 409 无 AI 使用记录；
    产物链读取失败 fail-open（只用会话事实）；缺省 artifact lister 惰性走 SQLite。
- 前端：`researchWritingApi.listAIDisclosureVenues()` / `generateAIDisclosure(sessionId, venue,
  toolName?)`（IPC `research_writing_ai_disclosure_venues` / `research_writing_generate_ai_disclosure`，
  manifest 544）；`AIDisclosurePanel`（FinalizeStage 后端会话模式，在双语摘要面板之后）：
  venue 下拉 + 「AI 工具名称（可选）」输入框 + 「生成 AI 使用声明」+ 声明正文 / uses 标签 /
  建议放置位置 / 必需要素 / 作者规则 / 政策快照 + 「复制声明」（剪贴板；不可用时提示手动复制）；
  在途请求按请求序号守卫（切会话不串结果）。
- 边界：使用事实只来自写作会话（大纲 / 分节正文 / 双语摘要 / 风格校准）与流水线产物链，
  导入已有稿件等手工稿不产生 AI 使用记录（端点 409）；正文是依据公开政策快照生成的草稿，
  投稿前请对照期刊最新要求与必需要素清单核对补全。
- 测试：`test_ai_disclosure.py` 25 例（venue 清单与别名 / uses 派生 / 受影响章节按 order 排序 /
  16 profile 占位符参数化渲染 / 中英兜底 / 端点 200/400/404/409 / 空 body 与 venue null /
  artifact 注入与 fail-open）；`AIDisclosurePanel.test.tsx` 9 例（含在途请求竞态、剪贴板失败、
  venue 回退、工具名）+ `FinalizeStage.test.tsx` 1 例。

## 十三、对标优化 P1：导出统一（GB/T 7714 + LaTeX）（2026-12-21）

> 对标 ARS finalize / PaperOrchestra LaTeX 链（M2 批次）

- `references.py`：`SUPPORTED_STYLES` 增 `gbt7714`（顺序编码制内联 `[n]`，
  参考文献 `[n] 作者. 题名[J]. 刊名, 年. 链接.`；无刊名用 `[EB/OL]`；>3 作者截断
  `et al`）。
- 新 `research_writing/latex_export.py`：`render_latex_bundle(draft, papers, style)`
  纯函数——Markdown 子集（标题/段落/**bold**/*italic*）→ LaTeX；`[cite:key]` →
  `\cite{bibkey}`（`sanitize_bib_key` 安全化 + 冲突去重）；被引文献生成 BibTeX 并
  内嵌 `filecontents*{references.bib}`（单 .tex 自足，`pdflatex→bibtex→pdflatex×2`）；
  未知 key 保留 `[cite:key]` 入 `unknown_keys`；`## References` 节跳过。
- `POST /research-writing/sessions/{id}/export` 的 `format` 增 `latex`
  （`.tex` + `application/x-tex`，`reference_count` = bib 条数）。
- 评测：benchmark 新类 `citation_format`（gbt7714 参考文献与 LaTeX bundle 断言）。

## 十四、相关文档

- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
- [§191 文献调研 HTTP API 与科研工作区接管](./191-literature-http-api.md)
- [§192 科研流水线阶段产物链与护照贯穿](./192-research-pipeline-artifact-chain.md)
