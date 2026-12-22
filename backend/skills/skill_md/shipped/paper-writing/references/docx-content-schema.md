# 论文 docx 的 office_create content 结构（完整示例）

> 仅在执行「生成 docx（office_create 一次成形）」步骤、需要完整字段形状时阅读。
> 核心规则已写在 SKILL.md 第 4 步：format_spec 只在用户明示格式要求时才细配；
> 参考文献节自动生成，标题不要写"参考文献"段；标题文本不要手写编号。

```json
{
  "title": "论文标题",
  "format_spec": {
    "page": {"size": "A4", "margins_cm": {"top": 2.5, "bottom": 2.5, "left": 3.0, "right": 3.0}},
    "body": {"font_size_pt": 12, "line_spacing": 1.5, "first_line_indent_cm": 0.74},
    "headings": {"h1": {"font_size_pt": 15, "bold": true}},
    "footer": {"page_number": true},
    "numbering": true,
    "toc": {},
    "figure_index": {},
    "table_index": {}
  },
  "metadata": {"author": "作者名", "keywords": "关键词1；关键词2"},
  "references": [{"key": "zhang2023", "ref_type": "journal", "title": "...", "authors": ["..."], "year": "2023", "source": "..."}],
  "citation_style": "gbt7714",
  "paragraphs": [
    {"text": "引言", "heading": "h1"},
    {"text": "如文献所述……", "citations": ["zhang2023"]}
  ]
}
```

要点：

- `toc` / `figure_index` / `table_index` 需要目录 / 插图清单 / 表格清单时才加；
- 生成时在 office_create 带 `refresh_toc: true`（需本机 Word + pywin32），
  交付即真页码，无需手动更新域；
- 正文"如图 N 所示 / 见表 N"用占位符 `{{fig:图题注}}` / `{{tbl:表题注}}`，
  生成时写成 Word 交叉引用域（更新域自动跟随题注重排；未匹配题注会生成
  失败并提示）；
- 引用标记不要手写 `[1]`——在段落 `citations` 里填 key，引擎自动编号。
