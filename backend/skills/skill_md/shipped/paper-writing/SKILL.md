---
name: paper-writing
description: 撰写期刊论文/学术论文的完整工作流——大纲确认、分章起草、结构化引用（GB/T 7714）、docx 生成与格式自检。当用户要写论文、投稿稿件、毕业论文正文时使用。
license: Apache-2.0
compatibility: 需要 Round 7-10 的 office 工具面（office_create 的 format_spec/references/citations、office_lint_word）；目录/图表目录/交叉引用与真页码刷新走 R39-R46 能力（office_refresh_toc 等）
when_to_use: 当用户要撰写期刊论文、学术论文、投稿稿件、毕业论文、课程论文的正文/摘要/参考文献,或用"写论文""帮我写论文""论文投稿""期刊投稿""毕业论文""课程论文""论文大纲""论文初稿"等表达时使用
allowed-tools: write_file office_create office_parse_bibtex office_lint_word office_repair_word office_refresh_toc ask_user_question
triggers: []
---

# 期刊论文写作

> shipped 基础版。`triggers` 留空——靠 `when_to_use` 语义判断激活；
> 用户可派生自定义版本并自行加触发词。
> 与 builtin WriterSkill 的关系：WriterSkill 产纯文本；本技能走 office
> 工具面产出**格式合规的正式 docx**。

## 触发条件

- "帮我写一篇关于 XX 的论文 / 期刊投稿"
- "把这份研究整理成毕业论文第三章"
- "写论文，格式按学校要求（页边距/字号/行距…）"

## 工作流（五步，不要跳步）

### 1. 大纲确认（必须先问）

用 `ask_user_question` 与用户确认：论文主题、目标章节结构（如 摘要/
引言/方法/实验/结论）、篇幅要求、是否有**单位格式要求**（页边距/字号/
行距/页码/标题样式）。格式要求将映射进 `content.format_spec`——
明确告诉用户"格式由引擎保证，正文不用手写编号"。

### 2. 分章起草（write_file 落盘）

逐章用 `write_file` 把草稿写成 markdown 落盘（如 `<工作区>/paper/01-引言.md`）。
落盘而非直接输出——长文不占上下文，便于用户逐章修订后再汇编。

### 3. 文献准备

- 用户给了 `.bib` 内容/文件 → 先调 `office_parse_bibtex` 解析为
  结构化条目；
- 没有文献文件 → 把用户提供的文献手工整理成 `references` 条目
  （每条必有唯一 `key`，如 `zhang2023`）。
- 引用标记不要手写 `[1]`——在段落 `citations` 里填 key，引擎自动编号。
- 正文"如图 N 所示 / 见表 N"不要手编 N——写占位符 `{{fig:图题注}}` /
  `{{tbl:表题注}}`，生成时写成 Word 交叉引用域（更新域自动跟随题注
  重排；未匹配题注会生成失败并提示）。

### 4. 生成 docx（office_create 一次成形）

调 `office_create`（doc_type=word），content 为
`{title, format_spec, metadata, references, citation_style, paragraphs}`
——完整 JSON 字段形状与要点读 `references/docx-content-schema.md`。

要点：`format_spec` 只在用户明示格式要求时才细配；参考文献节自动生成，
标题不要写"参考文献"段；标题文本不要手写编号（numbering 引擎生成）。
`toc`/`figure_index`/`table_index` 需要目录/插图清单/表格清单时才加；
生成时在 office_create 带 `refresh_toc: true`（需本机 Word + pywin32，
或事后调 `office_refresh_toc`），交付即真页码，无需手动更新域。

### 5. 自检与修复（交付前必做）

调 `office_lint_word`（file_path=生成的文档，format_spec 与第 4 步一致）。
- 样式/编号/题注类违规 → `office_repair_word`（同 format_spec）自动修复
  （默认写 -repaired.docx 新文件），修复后自动复检；
- 引用类违规（citation/coverage）不可自动修——补齐缺失引用标记或核对
  references 后重新生成；
- 迭代直到 `ok=true` 或用户接受。

## 按需参考

- 执行第 4 步、需要 office_create content 的完整字段形状（JSON 示例 + 要点）时，
  读 `references/docx-content-schema.md`
- 用户要求进阶版式（页眉页脚 / 分节 / 图表目录 / 真页码刷新）或数据附表
  （问卷统计 / 实验数据 xlsx）时，读 `references/format-capabilities.md`

## 不做的事（YAGNI）

- ❌ 不自动下载文献全文（联网检索走 academic-search 技能，人工确认入库）
- ❌ 不预设期刊专用模板（编辑部模板场景走 office_analyze_word_template +
  office_fill_word_template，那是模板填充通路）
- ❌ 不替用户做学术判断（创新点/结论表述由用户确认）
