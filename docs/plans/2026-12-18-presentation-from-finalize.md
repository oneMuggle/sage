# 定稿演示文稿：汇报 PPT / 海报 PPT（P2-7 后半）

## 背景与目标

对标评估（2026-12-14）P2-7 后半：「把现有 ppt-master/office 接入定稿做 poster/汇报 PPT
（对标 ResearchStudio Reel 与 nature-paper2ppt）」。

现状：Office 侧已有确定性 PPTX 生成能力（`backend/office/ppt.py` 的 `generate_ppt`：
标题/要点/演讲者备注/版式 `title|title_content|blank`，python-pptx），但研究流水线的定稿
阶段只有 Word/Markdown/PDF 导出，没有「从稿件一键做汇报 PPT / 海报 PPT」的入口。

方案：LLM 从已汇编稿件抽取**严格 JSON 演示大纲**（只依据稿件、不得编造数据），再复用
`generate_ppt` 确定性构建 `.pptx`，与文档导出同款 base64 信封下发（前端 `downloadBase64File`
落盘），并登记 `finalize/presentation` 产物。

- **talk（汇报 PPT）**：3–20 页——标题页 / 背景与问题 / 研究缺口 / 方法 / 主要结果 /
  讨论 / 局限 / 结论（按稿件实际内容取舍，目标 6–12 页）；每页要点 ≤8 条；演讲者备注 1–3 句。
- **poster（海报 PPT）**：单页——标题 + 4–6 条分区要点（背景 / 方法 / 主要结果 / 结论）。

## 涉及的文件与模块

后端
- 新增 `backend/research_writing/presentation.py`（纯函数 + LLM 抽取）：
  - `normalize_presentation_kind(raw)`（`talk` / `poster`，其余 ValueError → 400）；
  - `build_presentation_messages(draft, kind)`（系统提示硬约束：只依据稿件、不编造数据、
    每页要点一句话、严格 JSON）；
  - `parse_presentation_outline(raw, kind)` 严格 JSON（围栏容忍；title ≤200；slides 数量：
    talk 3–20 / poster 恰 1；每页 title ≤200、bullets ≤8 条每条 ≤200 字、notes ≤1500 字；
    poster 至少 1 条要点、talk 内容页每页至少 1 条要点）；
    `PresentationParseError(ValueError)`；
  - `generate_presentation_outline(llm, draft, kind)`（`llm.chat(messages=...)`；LLM 异常/
    空响应 → RuntimeError，解析失败 → PresentationParseError）；
  - `build_pptx_from_outline(outline, *, output_dir)` —— 复用
    `OfficePptGenerateRequest` / `PptSlideSpec` / `PptLayoutName`（talk 首页 `title` 版式、
    其余 `title_content`；poster 单页 `title_content`）调 `generate_ppt(req, output_dir=...)`；
  - `presentation_filename(title, kind)`（安全文件名 + `-slides` / `-poster` 后缀）。
- 修改 `backend/research_writing/enhancements_router.py`：新增
  `POST /api/v1/research-writing/sessions/{session_id}/presentation` body `{kind?: "talk"}`：
  需已汇编 draft（409）、非法 kind 400、无 LLM 503、LLM 失败 502、解析失败 422、PPTX 构建
  失败 500；响应 `{filename, mime, content_base64, slide_count, kind, title}`（经
  `run_in_threadpool` 在临时目录生成后读 bytes，不落工作区）。
- 修改 `backend/research_pipeline/handoff.py`：FINALIZE 允许 kind 追加 `presentation`。
- 测试：新增 `backend/tests/research_writing/test_presentation.py`（prompt/解析/生成/pptx
  读回 + 路由错误码）。

前端
- `src/shared/api/researchWritingApi.ts`：`WritingPresentationResult` +
  `generatePresentation(sessionId, kind)`。
- `electron/commandRoutes/research_writing.ts`：IPC `research_writing_generate_presentation`
  （POST `/sessions/{id}/presentation`），manifest 542。
- `src/features/research-workspace/stages/FinalizeStage.tsx`：后端会话模式下新增
  「生成汇报 PPT（.pptx）」与「生成海报 PPT（单页 .pptx）」按钮（busy 共用 `presentation`），
  成功后 `downloadBase64File` + 登记产物 `finalize/presentation`（metadata `{kind, slide_count}`）。
- 测试：`FinalizeStage.test.tsx` 新增用例（调用参数、下载调用、产物登记）。

文档
- `docs/technical/193-research-writing-sections.md`：新增「§十一 定稿演示文稿：汇报 PPT /
  海报 PPT」并顺延相关文档；
- `docs/technical/192-research-pipeline-artifact-chain.md`：finalize 行追加 `presentation`；
- `docs/technical/README.md` 对应行；`research-project` SKILL.md 能力描述补充。

## 实施步骤

- [x] 步骤 1：presentation.py（prompt / 解析 / LLM 抽取 / PPTX 构建）+ 单测
- [x] 步骤 2：enhancements_router 端点 + handoff 追加 kind + 路由测试
- [x] 步骤 3：前端 API / IPC / FinalizeStage 按钮 + manifest + 前端测试
- [x] 步骤 4：文档（§193 / §192 / README / SKILL.md）
- [ ] 步骤 5：代码审查修复、双分支 PR、CI、合并

## 验收

- 后端：解析边界（围栏/缺字段/非数组/talk 与 poster 页数约束/截断）；fake LLM 生成；构建的
  pptx 可被 python-pptx 重新打开且页数匹配；端点 200/400/409/422/502/503；handoff kind 合法。
- 前端：点击两种按钮调用对应 kind、下载 base64 文件、登记产物；IPC contract 与 manifest 542。
- py38 兼容、ruff、typecheck、eslint、prettier、架构棘轮通过。
