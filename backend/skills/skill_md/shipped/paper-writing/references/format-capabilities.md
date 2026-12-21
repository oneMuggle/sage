# 版式补充能力 + 数据表附表（可选）

> 当用户要求页眉页脚/分节/目录真页码/图表目录等进阶版式，或需要数据附表
> （问卷统计/实验数据 xlsx）时阅读；基础论文流程不需要这些。

## 版式补充能力

- 标题层级支持 h1-h5（四级/五级标题编号 1.1.1.1 自动续排）
- 首页不同页眉页脚（封面页无页眉/不同页脚，first_page_different）
- 奇偶页页眉页脚（odd_even_pages，书籍排版场景）
- 横排分节（section_breaks：宽表格页单独横排，其余纵向）
- 目录域（toc）+ **真页码刷新**：office_create 带 `refresh_toc: true`
  或事后调 `office_refresh_toc`（Word COM）；无 Word 环境在 Word 里
  Ctrl+A → F9 手动更新
- 图表目录（figure_index / table_index：插图清单/表格清单各占一页，
  收录 SEQ 题注；随刷新域一并得真页码）
- 交叉引用占位符（{{fig:题注}}/{{tbl:题注}} → REF 域）
- 嵌入照片/扫描件 >8MB 时，本机装有 Pillow 会自动压缩到阈值内
  （`pip install -r backend/requirements-optional.txt`）；未安装则
  >10MB 的图会被拒绝，请先手工压缩

## 数据表附表（可选）

论文需要数据附表（问卷统计/实验数据）时，用 `office_create`（doc_type=excel）
生成 xlsx：`header_style` 表头样式、`freeze_header` 冻结首行、
`autofit_columns` 自适应列宽、`number_formats` 数字格式（金额/百分比）、
`conditional_formats` 数据条/色阶、`data_validations` 下拉选项、
`print_setup` 打印横向单页宽——跟 Sage 说需求即可，无需手写格式。
文档核心属性（作者/主题/关键词，`metadata`）与 Word 侧同款支持。
