# 写作增强：anti-leakage 标注、风格校准、双语摘要（P1-6）

## 背景与目标

对标评估（2026-12-14，`/home/fz/project/academic` ARS `academic-paper`）P1 第 6 项
「写作加 anti-leakage 标注、风格校准、双语摘要」：

- **anti-leakage**（`academic-paper/references/anti_leakage_protocol.md`）：写作时优先使用
  会话材料（brief / 文献卡片 / 证据片段 / claims）而非模型参数化记忆；材料未覆盖的大纲要点
  写 `[MATERIAL GAP]` 占位，不凭记忆补全。
- **风格校准**（`shared/style_calibration_protocol.md`）：从用户历史稿件提取风格画像
  （句长分布 / 段落长度 / 衔接词 / 谨慎措辞 / 引述动词），写作时作为软性指引；
  优先级：学科规范（硬性）> 目标期刊惯例（强）> 个人风格（软性）。
- **双语摘要**（`academic-paper/agents/abstract_bilingual_agent.md`）：中英文两版摘要
  独立撰写（非逐字翻译）、结构对齐、摘要不含引用 + 各 3-6 个关键词。

## 涉及的文件与模块

后端（`backend/research_writing/`）
- 新增 `anti_leakage.py`（`[MATERIAL GAP]` 标记提取）、`style_profile.py`（确定性风格画像）、
  `bilingual_abstract.py`（双语摘要 prompt + 严格 JSON 解析）、`enhancements_router.py`
  （会话级 style-profile / bilingual-abstract 端点子路由；主 router 733 行，避免超 800 棘轮）。
- 修改 `prompts.py`（分节写作系统提示加材料隔离指令；`build_section_writing_messages` 接受
  `style_profile` 注入风格校准块）、`quality_check.py`（新增 advisory kind `material_gap`）、
  `section_writer.py` / `agent_writer.py`（透传 `style_profile`；工具循环 guidance 提示
  `[MATERIAL GAP]`）、`models.py` / `store.py`（写作会话新增 `style_profile` /
  `bilingual_abstract` 两列 + 幂等迁移）、`router.py`（DTO 增 `style_profile` /
  `bilingual_abstract` / 读时派生 `material_gaps`；挂子路由；生成章节传 style_profile；
  standalone 路由接 LLM）。

前端（`src/features/research-workspace/`、`src/shared/api/`、`electron/`）
- `researchWritingApi.ts` 新增类型与 4 个方法；`electron/commandRoutes/research_writing.ts`
  新增 4 个 IPC；重新生成 `electron/ipc-manifest.json`。
- 新增 `components/writing/StyleCalibrationPanel.tsx`、`BilingualAbstractPanel.tsx`、
  `BilingualAbstractRenderer.tsx`；`WritingWorkspace.tsx` 挂风格校准面板 / 材料缺口提示 /
  双语摘要面板；`WritingStage` 章节卡 quality 标签加 `material_gap`；`FinalizeStage.tsx`
  增材料缺口提示 + 双语摘要；新增 `standalone/BilingualAbstractTool.tsx` +
  `StandaloneToolPage` 第 6 页签「双语摘要」（`?tool=bilingual-abstract`）。
- `research-project` SKILL.md 单环节清单更新。

## 技术方案

### anti-leakage
- `MATERIAL_GAP_RE = r"\[MATERIAL\s+GAP(?:\s*[:：]\s*([^\]\n]*))?\]"`（IGNORECASE）。
  `extract_material_gaps(text, max_gaps=20)` → `MaterialGap{note, snippet, paragraph}`。
- `SYSTEM_SECTION_WRITING` 增材料隔离硬约束：事实性内容（主张、数据、引用、实验流程）只能
  来自给定材料；材料未覆盖的大纲要点写 `[MATERIAL GAP: 缺口说明]` 占位；不得引入白名单外引用；
  方法节只描述材料记载的实验设置与流程。
- `check_writing_quality` 句子含标记 → `material_gap` advisory（不阻塞确认）。
- `WritingSessionDTO.material_gaps` 读时从 `session.draft` 派生（汇编稿 / 导入稿适用）；
  分节写作期间看每节 quality 的 `material_gap`。
- 前端章节卡 kind 标签「材料缺口」；汇编视图与定稿页展示未补齐缺口数量与摘录（纯提示）。

### 风格校准
- 纯函数 `build_style_profile(samples)` → `StyleProfile`（sample_count / sentence_count /
  paragraph_count / avg_sentence_words / sentence_length_std / avg_sentences_per_paragraph /
  hedging_terms / transition_terms / reporting_verbs top-3）；`to_dict` / `from_dict`
  （容错返回 None）/ `format_style_guidance`（优先级声明 + 统计摘要）。
- `POST /api/v1/research-writing/sessions/{id}/style-profile` `{samples: [str]}`（1-5 篇，
  空 400）→ 存 `writing_sessions.style_profile_json`，返回会话 DTO；
  `DELETE .../style-profile` 清除。
- `build_section_writing_messages(..., style_profile=...)` 追加「风格校准（软性指引）」块；
  `generate_section` 把 `session.style_profile` 透传给单发与 agentic writer。
- 前端 `StyleCalibrationPanel`：粘贴样本（`---` 分隔多篇）→ 分析；展示画像摘要；清除。

### 双语摘要
- `generate_bilingual_abstract(llm, draft, language_pair="zh-en")`：prompt 要求两版独立撰写、
  结构对齐、摘要无引用、中文 200-300 字 / 英文 150-250 词、各 3-6 个关键词；
  严格 JSON `{"zh": {"abstract","keywords"}, "en": {...}}`；parse 容错 ```json 围栏，
  失败抛 `ValueError` → `RuntimeError`。
- `POST /api/v1/research-writing/sessions/{id}/bilingual-abstract` `{language_pair?}`：
  需已汇编 draft（否则 409）；无 LLM 503；解析失败 422；结果存
  `writing_sessions.bilingual_abstract_json`，返回会话 DTO。
- `POST /api/v1/research-writing/standalone/bilingual-abstract` `{draft, language_pair?}`：
  空 draft 400；非法语言对 400；无 LLM 503；解析失败 422；不落库，返回 `{language_pair, zh, en}`。
- 前端 `BilingualAbstractPanel`（挂 WritingWorkspace 汇编视图 + FinalizeStage）+
  单环节第 6 页签「双语摘要」。

### 存储迁移（幂等）
- `ensure_schema` PRAGMA 检查后 `ALTER TABLE writing_sessions ADD COLUMN style_profile_json TEXT`
  / `bilingual_abstract_json TEXT`（旧库安全）。

## 实施步骤

- [x] 步骤 1：后端纯函数模块（anti_leakage / style_profile / bilingual_abstract）+ 单测
- [x] 步骤 2：prompts / quality_check / section_writer / agent_writer 注入与透传 + 单测
- [x] 步骤 3：models / store 两列 + DTO 读时派生 + 子路由端点（style-profile /
      bilingual-abstract / standalone）+ 路由测试
- [x] 步骤 4：前端 API + IPC + 面板 / 页签 + 前端测试 + manifest 再生成
- [x] 步骤 5：文档（技术手册 §193 / §202 / README、SKILL.md）
- [ ] 步骤 6：代码审查修复、双分支 PR、CI、合并

## 验收

- 单元测试：anti-leakage 标记提取 / quality kind / prompt 含材料隔离；风格画像统计与注入；
  双语摘要解析 / 生成 / 端点错误码（400 / 409 / 422 / 503）。
- 前端：风格校准面板读写、汇编视图材料缺口提示、双语摘要生成与展示、单环节「双语摘要」页签。
- IPC manifest 与 backend 路由契约测试通过；py38 兼容（typing 用 Py3.8 原生形态）；
  架构棘轮（新文件 ≤800 行、主 router 不超限）。
- 全量回归：research_writing 后端 + research-workspace 前端 + contract 测试。

## 风险评估与依赖

- 依赖既有 `research_writing` store / router / 前端工作台；不新增第三方依赖。
- win7 同步：两分支文档章节号不同（main §193 → win7 §197、main §202 → win7 对应章），
  cherry-pick 时手工解 README 索引冲突。
- 风格画像 / 双语摘要均为幂等 JSON 列，旧会话缺列值按 None 处理，向后兼容。
