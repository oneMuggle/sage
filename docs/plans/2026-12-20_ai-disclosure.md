# 定稿 AI 使用声明（AI-use disclosure）

## 背景与目标

2026-12-14 对标评估 P2-7 剩余子项：「AI 使用声明/期刊披露（15 venue 级别规则可裁剪为常用清单）」。

参考项目 ARS 的 disclosure mode 有 15 个 venue 级政策与一整套多阶段协议；Sage 取其常用清单化：

- 新增后端模块 `backend/research_writing/ai_disclosure.py`（确定性，不调 LLM）：常用 venue 披露
  政策清单 + 通用模板，按流水线里实际存在的 AI 使用记录填模板生成披露草稿；
- 会话级端点 `POST /api/v1/research-writing/sessions/{session_id}/ai-disclosure`
  body `{venue?: "generic", tool_name?}`；`GET /api/v1/research-writing/ai-disclosure/venues`
  列出 venue 选项；
- 前端 FinalizeStage 新增「AI 使用声明」面板（选 venue → 生成 → 展示声明 + 复制 +
  必需要素 / 放置位置 / 作者规则 / 政策快照提示）；
- 文档 §193 §十二 / README / SKILL.md（顺带补上规划大纲持久化的一行说明）。

## 技术方案

### venue 清单（15 + 通用）

generic（通用）、iclr、neurips、acl（含 EMNLP）、nature、science、ieee、elsevier（含 The Lancet）、
icmje、jama、bmj、nejm、plos、frontiers、zhhlzzs（中华护理杂志社，中文）、eyescience
（国际眼科杂志，中文）。

每个 profile：key / name / aliases / language / placement（建议放置位置）/ required_elements
（必需要素清单）/ authorship_rule / statement_template（占位符 `{tool}` `{uses}` `{sections}`）/
policy_note / source_url / access_date。

### 使用事实派生（确定性）

`collect_disclosure_uses(session, artifacts)`：

- session：`outline` → `outline`；任一分节有正文 → `drafting`；`bilingual_abstract` →
  `bilingual_abstract`；`style_profile` → `style_profile`；
- artifacts.kind：`literature_run` / `passport` → `literature_search`；`review_report` →
  `peer_review_simulation`；`revision_delta` → `revision_assistance`；`integrity_report` →
  `integrity_check`；`presentation` → `presentation`；`process_record` → `process_reflection`。
- `affected_sections(session)`：取大纲节标题（无大纲则留空 → 渲染「稿件正文」/ the manuscript）。
- 无任何使用记录 → 409。

### 端点

- `GET /api/v1/research-writing/ai-disclosure/venues` → `[{key, name, language, placement}]`
- `POST /api/v1/research-writing/sessions/{session_id}/ai-disclosure` →
  `{venue, venue_name, language, placement, statement, uses: [{key, label}], required_elements,
  authorship_rule, policy_note, source_url, access_date}`
  - 400 非法 venue / 404 未知会话 / 409 无 AI 使用记录；产物链读取失败 fail-open（只用会话事实）。
  - venue 名称 / 别名大小写不敏感归一化；`tool_name` 可自定义工具名。
- 独立子路由 `disclosure_router.py`（主 router 已贴 800 行棘轮），由 `create_writing_router`
  挂载；缺省 artifact lister 惰性走 SQLite（不新增 `main.py` 行）。

### 前端

- `researchWritingApi.listAIDisclosureVenues()` /
  `generateAIDisclosure(sessionId, venue, toolName?)` + IPC
  `research_writing_ai_disclosure_venues` / `research_writing_generate_ai_disclosure`
  （manifest 544）。
- `components/AIDisclosurePanel.tsx`：venue 下拉 + 「生成 AI 使用声明」+ 声明正文展示 +
  「复制声明」（navigator.clipboard）+ uses 标签 + 必需要素清单 + 作者规则 + 政策快照提示。
- FinalizeStage：在双语摘要面板后渲染。

## 涉及的文件与模块

后端
- 新增 `backend/research_writing/ai_disclosure.py`（profiles / uses 派生 / 渲染）
- 新增 `backend/research_writing/disclosure_router.py`（venues 列表 + 生成端点）
- 修改 `backend/research_writing/router.py`（`include_router` 子路由）
- 新增 `backend/tests/research_writing/test_ai_disclosure.py`

前端
- `src/shared/api/researchWritingApi.ts`：类型 `AIDisclosureVenue` / `AIDisclosureUse` /
  `AIDisclosureResult` + `listAIDisclosureVenues` / `generateAIDisclosure`
- `electron/commandRoutes/research_writing.ts`：IPC `research_writing_ai_disclosure_venues`（GET）/
  `research_writing_generate_ai_disclosure`（POST）；`electron/ipc-manifest.json` 544 条
- 新增 `src/features/research-workspace/components/AIDisclosurePanel.tsx`；修改
  `src/features/research-workspace/stages/FinalizeStage.tsx` 与 `__tests__/FinalizeStage.test.tsx`

文档
- `docs/technical/193-research-writing-sections.md`：新增「§十二 定稿 AI 使用声明」并顺延相关文档；
- `docs/technical/README.md` 对应行；`research-project` SKILL.md 能力描述（含规划大纲持久化一行）。

## 实施步骤

- [x] 步骤 1：ai_disclosure.py（venue profiles / uses 派生 / 渲染）+ 单测
- [x] 步骤 2：disclosure_router.py 端点 + router 挂载 + 路由测试
- [x] 步骤 3：前端 API / IPC / AIDisclosurePanel / FinalizeStage + manifest + 前端测试
- [x] 步骤 4：文档（§193 §十二 / README / SKILL.md）
- [ ] 步骤 5：代码审查修复、双分支 PR、CI、合并

## 验收

- 后端：venue 归一化 / 别名、uses 派生（session + artifacts）、模板占位符全部替换、中文 venue
  中文声明、端点 200/400/404/409、artifact 注入生效。
- 前端：面板加载 venues、生成展示声明、复制、错误提示；IPC contract 与 manifest 544。
- py38 兼容、ruff、typecheck、eslint、prettier、架构棘轮通过。
