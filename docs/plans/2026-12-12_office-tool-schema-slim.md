# Office 工具 schema 瘦身（上下文成本）

> 2026-12-12 · 分支 `feat/context-mgmt-p2h-office-schema-slim` · 双分支交付（main + release/win7）

## 背景与目标

工具 schema 随每个请求固定注入，是上下文成本里可量化的部分。实测（`standard`
harness 全量 102 工具）：

| 指标 | 当前值 |
|---|---|
| 全部工具 schema | **30,047 tokens** |
| office 系 11 工具合计 | **10,636 tokens** |
| `office_create` 单工具 | **6,491 tokens**（全量 21%） |
| └ `content.format_spec` | 2,526（其中 headings h1–h5 重复 5 份 = 669） |
| └ `content.sheets` 高级格式（条件格式/数据验证/打印设置） | 659 |
| `office_update` 单工具 | 1,574（描述 602） |

`office_create` 的 schema 大量重复（h1–h5 五份同样的 8 字段样式）且长尾高级
字段（format_spec 深层版式、Excel 条件格式/打印设置）在绝大多数请求中不会
用到，却按固定成本注入。

目标：在不损失模型可用性的前提下压缩 office 工具 schema——**保留全部合法
键的可发现性**（`WordFormatSpec`/`Excel*Spec` 均为 `extra="forbid"`，模型必须
按名传字段），把重复结构折叠为紧凑清单式描述；并用预算守卫测试锁定收益。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/tools/office_create_tool.py` | `_build_schema` 的 `content` 子 schema 重写：format_spec 折叠为清单式描述（完整键清单）、sheets 高级格式折叠、整体描述压缩 |
| `backend/tools/office_update_tool.py` | 描述与 `ops` 子 schema 压缩（键清单保留） |
| `backend/tests/unit/test_tool_schema_budget.py` | 新增：office_create ≤ 3,800 / office_update ≤ 1,200 tokens；关键键清单仍可见 |

## 技术方案

1. **format_spec 折叠**（2,526 → ~350）：用单个 `object` + 清单式 description
   给出完整键清单（page/body/headings{h1..h5}/title/caption/table_text/
   header/footer/numbering/bibliography/toc/first_page_*/even_*/section_breaks/
   figure_index/table_index 及其子键），键清单从 `backend/office/models/_word_gen.py`
   的 Pydantic 模型逐字段核对（含旧 schema 漏掉的 `first_line_indent_chars`、
   `width_cm/height_cm/line_numbering` 等），保证 `extra="forbid"` 下模型可
   按名传参。
2. **sheets 高级格式折叠**（659 → ~180）：`conditional_formats` /
   `data_validations` / `print_setup` 改为自由对象 + 清单式描述（rule_type/
   range/icon_style/color/min_color/max_color/fill_color；range/options/
   allow_blank/prompt_title/prompt；orientation/fit_to_width/print_area/
   title_rows/margins_cm{top,bottom,left,right}/print_header/print_footer）。
3. **描述压缩**：content 根描述（455 → ~250，保留 markdown 字符串支持与
   `{{fig:}}/{{tbl:}}/{{fn:}}/{{en:}}` 占位符契约）；paragraphs/tables/
   images/references/charts/slides 的长描述收紧；office_update 描述压缩。
4. **预算守卫**：新增单测锁上限，防止 schema 回涨。

不改执行/解析路径：schema 仅面向模型；office 层 Pydantic 校验与 handler
行为不变。

## 实施步骤

- [x] 步骤 1：新增 `test_tool_schema_budget`（先红：office_create 6,491 > 上限）
- [x] 步骤 2：重写 `office_create.content` schema（format_spec/sheets/描述 → 3,745，含顶层键类型声明）
- [x] 步骤 3：压缩 `office_update` schema（1,574 → 970，去重操作清单）
- [x] 步骤 4：office 相关单测/集成 + 契约测试 1,526 passed；两个 office 工具 −3,350/请求
- [x] 步骤 5：ruff / py38 / 架构门禁全绿
- [ ] 步骤 6：技术归档 §8.20；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 7：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- **模型可用性**：删去深层结构后，模型依赖描述清单构造 format_spec/条件格式
  参数；键清单必须完整，否则 `extra="forbid"` 会拒绝请求。缓解：键清单从
  Pydantic 模型逐项核对 + 关键键清单单测。
- **不覆盖**：其余大工具（web_fetch 787 / schedule_task 633 等）与工具按需
  披露（tool_search）不在本批；如后续继续压缩可复用本预算测试。
- 预算测试口径与生产一致（`json.dumps` + `token_estimator.estimate_tokens`）。
