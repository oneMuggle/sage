# 软著材料自动生成（<code>soft_copyright</code> 能力产品化）

> 计划日期：2026-01-01
> 状态：实施中
> 关联：技术 177 章（Word 版式控制与模板填充 P0）、2026-11-26 LLM_Multi 软著实测

## 1. 背景与目标

### 背景

- 2026-11-26 已用**独立脚本**（`软著/_build/`）以 LLM_Multi 为样例跑通软著材料
  （源代码文档 + 用户说明书 + 合作协议），验证了版式规范：
  - 源程序文档：前 30 页 + 后 30 页（每页 50 行、连续行号 `w:lnNumType`、
    代码 Times New Roman 10.5pt 固定行距 14pt）、页眉「软件名称 +
    制表位 + 第 X 页 共 Y 页（PAGE/NUMPAGES 域 + `updateFields`）」；
  - 用户说明书：封面（42pt/48pt）+ h1 16pt/outlineLvl 0 + h2 14pt/outlineLvl 1 +
    正文 12pt 宋体首行缩进 2 字符（480 twips）+ 段后 156 twips。
- 该次实测的缺口（P0）已由 PR #3334 产品化为 office 的 FormatSpec 行号 /
  整块模板填充 / 格式转换，但**「从程序代码一键生成软著材料」本身尚未进入
  Sage 产品**：`backend/research_project/models.py` 的
  `OutputType.SOFTWARE_COPYRIGHT` 仅有枚举值，spec 中「M4 软著材料生成」
  未实现，仓库中没有任何源码遍历/代码清单/说明书草稿服务。

### 目标

在 Sage 后端新增 `soft_copyright` 域，实现**根据程序代码自动完成软著材料
编写**：

1. **源程序文档**（`源代码.docx`）：确定性扫描代码目录 → 按 50 行/页 ×
   30 页标准截取（≤3000 行全量；超出取头部 1500 + 尾部 1500）→ 输出带
   连续行号、页眉页码域的规范 docx；
2. **用户说明书**（`用户说明书.docx`）：从项目事实（README、模块
   docstring、入口、依赖、代码量统计）确定性生成五章草稿（引言 / 系统
   概述 / 系统安装 / 软件功能 / 技术支持），并支持调用方传入自定义
   blocks 覆盖（供 LLM 撰写充实内容的路径）；
3. **暴露面**：REST API（`/api/v1/soft-copyright/*`）+ 2 个 Agent 工具
   （`software_copyright_scan` / `software_copyright_generate`），对话式
   即可触发；不做前端 UI（沿用 patent 线的后端先行先例）。

## 2. 涉及的文件与模块

### 新增 `backend/soft_copyright/`（包名避开 stdlib `copyright`）

| 文件 | 职责 |
|---|---|
| `__init__.py` | 版本标记 |
| `source_collector.py` | 确定性源码扫描：有序遍历、排除目录、扩展名过滤、utf-8→gbk 解码、单文件体积上限 |
| `listing_planner.py` | 清单规划：容量 = 行/页 × 页/侧；≤容量全量取，否则头尾各半；页数估算与统计 |
| `docx_layout.py` | OOXML 版式工具（移植自已验证的参考脚本 `docx_utils.py`）：页面/网格/行号（按 schema 顺序插入）/页眉域/字体/outline/域更新 |
| `docx_source.py` | 源程序文档构建：封面 → 分节 → 行号节 → 代码段 → 保存 |
| `manual_facts.py` | 项目事实提取：README 摘要、入口点、依赖（requirements.txt / package.json / pyproject）、模块 docstring、代码量统计 |
| `manual_blocks.py` | 说明书块模型（h1/h2/b/p）+ 五章草稿生成（事实驱动） |
| `docx_manual.py` | 说明书 docx 构建：封面 + 块渲染（版式与参考脚本一致） |
| `service.py` | 编排与围栏：workspace 校验、输出目录 resolve_within、原子写、拒绝覆盖、警告收集 |
| `router.py` | REST 端点（prefix `/api/v1/soft-copyright`，薄 DTO + 纯函数） |

### 新增 `backend/tools/soft_copyright_tool.py`

- `software_copyright_scan`（READ）
- `software_copyright_generate`（WRITE_LOCAL）

### 修改的接线文件

| 文件 | 改动 |
|---|---|
| `backend/main.py` | `include_router(create_soft_copyright_router())` |
| `backend/domain/tool_names.py` | 新增 `SOFT_COPYRIGHT_TOOLS` 组并入 `ALL_BUILTIN_TOOL_NAMES` |
| `backend/tools/tool_bundles.py` | 新 bundle + `_install_soft_copyright` + `BUNDLES` 登记（顺序敏感） |
| `backend/tools/permissions.py` | `TOOL_CAPABILITIES` 两条 + `_BOUNDARY_SPECS`（generate 的 `workspace_path`/`output_dir`） |
| `backend/agents/profiles.py` | 种子工具按 office 先例挂入 |
| `backend/tests/unit/test_tool_bundles_parity.py` | 快照：名字表 + 计数 + bundle 名表 |
| `backend/tests/unit/test_tool_capabilities.py` / `test_risk.py` / `test_specialist_tool_packs_drift.py` | 漂移守卫同步（后者走 `_INTENTIONALLY_UNPACKED`） |
| `architecture-baseline.json` | 仅当接线文件超线时按协议 bump 对应条目 |

### 新增测试 `backend/tests/unit/soft_copyright/`

- `test_source_collector.py`、`test_listing_planner.py`、`test_docx_source.py`、
  `test_manual_facts.py`、`test_manual_blocks.py`、`test_docx_manual.py`、
  `test_service.py`、`test_router.py`、`test_soft_copyright_tool.py`

### 文档（合并后追加）

- 技术手册 §269（`docs/technical/269-soft-copyright-materials.md`）
- 用户手册 68 章 + 两级 README 索引行；并入后删除本计划文档

## 3. 技术方案

### 3.1 源程序文档（对照参考脚本行为逐项复刻）

- 版式常量（A4 21×29.7cm；左右边距 3.17 / 上下 2.54；页眉距 1.5 /
  页脚距 1.75；版心宽 14.66cm；正文 12pt / h1 16pt / h2 14pt；
  代码 10.5pt Times New Roman 固定行距 14pt；页面网格 linePitch=312）。
- 结构：第 1 节（封面：软件名 42pt 居中空 8 段 → 「源代码」48pt 空 10 段；
  节 1 写入页眉 = 软件名 + 右制表位 14.66cm + 「第 PAGE 页 共 NUMPAGES 页」
  9pt 加粗域 + 底边框）；`add_section(NEW_PAGE)` 后第 2 节（同页面设置 +
  `w:lnNumType countBy=1 restart=continuous`，**按 `w:sectPr` schema 顺序
  （`pgMar` 之后、`cols`/`docGrid` 之前）插入**），逐行代码段落。
  第 2 节继承第 1 节页眉（python-docx 默认 link-to-previous，与参考产物一致）。
- 行选择：单侧容量 `side = lines_per_page × pages_per_side`（默认
  50×30=1500）；总容量 `2 × side`（3000）。`total <= 2×side` → 全量；
  否则 `[:side] + [-side:]`（头部 1500 + 尾部 1500）。
- 保存前 `w:updateFields=true`（Word 打开自动刷新 PAGE/NUMPAGES 域）。

### 3.2 源码扫描契约（`source_collector`）

- 遍历工作区内 `<sub_dir>`（默认根），**排序遍历**保证确定性；
- 默认排除目录：`__pycache__/.git/node_modules/dist/build/.venv/venv/.idea/.vscode/.mypy_cache/.pytest_cache`；
- 默认扩展名 `("py",)`，可传 `extensions` 覆盖；
- 解码 `utf-8` → `gbk`（`errors="replace"` 兜底），逐行 `rstrip()`；
- 单文件 > 2MB 跳过并记入 `warnings`；总文件数上限 2000（超出截断并警告）。

### 3.3 用户说明书

- 块模型：`{kind: "h1"|"h2"|"b"|"p", text}`（h1/h2 标题、b 加粗段、p 正文段），
  上限 5000 块、单块 ≤ 10000 字符（与 refill 口径一致）；
- 确定性草稿（`manual_blocks.build_draft_blocks(facts)`）五章：
  1 引言（编写目的 / 开发背景 / 术语定义）、2 系统概述（用途 / 功能及
  特点 / 编程语言）、3 系统安装（运行环境 / 安装步骤）、4 软件功能
  （按模块 docstring 分节）、5 技术支持；
- 事实驱动字段：软件名/版本、语言与代码量、依赖清单、入口点、README
  摘要、模块列表；事实不足处使用中性通用表述，响应 `warnings` 提示
  人工审阅后提交；
- 渲染版式与参考脚本一致（封面 42pt/48pt、h1/h2 outlineLvl 0/1、
  正文首行缩进 480 twips / 段后 156 twips、页眉同源代码文档）。

### 3.4 REST API（薄 DTO，py38/pydantic1 兼容注解风格）

| 端点 | 请求 → 响应 |
|---|---|
| `POST /api/v1/soft-copyright/scan` | `{workspace_path, sub_dir?, extensions?}` → `{stats, facts}` |
| `POST /api/v1/soft-copyright/generate` | `{workspace_path, software_name, version?, output_dir?, sub_dir?, extensions?, include_source?, include_manual?, lines_per_page?, pages_per_side?, blocks?, overwrite?}` → `{source?, manual?, stats, warnings}` |
| `POST /api/v1/soft-copyright/manual/generate` | `{workspace_path, software_name, version?, output_dir?, blocks?, overwrite?}` → 仅说明书路径（LLM 充实内容的路径） |

### 3.5 输出安全

- `workspace_path` 必须存在且是目录（复用 `office.storage.validate_workspace`）；
- 输出目录经 `office.path_safety.resolve_within(workspace, ...)` 锁定在
  工作区内，默认 `<workspace>/soft_copyright/`；
- 文件名走 `validate_supported_filename` 口径；目标已存在需 `overwrite=true`；
  临时文件 + `os.replace` 原子落盘。

### 3.6 Agent 工具

- `software_copyright_scan`（`READ`，`requires_tool_context=False`）：
  返回扫描统计 + 事实摘要；
- `software_copyright_generate`（`WRITE_LOCAL`）：参数
  `workspace_path`（必填）、`software_name`（必填）、`version`、
  `output_dir`、`include_manual`（默认 true）；内部 `_enforce_workspace`
  校验路径，执行后经既有 artifact 机制登记产物。

## 4. 实施步骤

- [x] M1 计划文档（本文件）
- [x] M2 扫描与清单规划：`source_collector` + `listing_planner` + 单测
- [x] M3 源程序文档：`docx_layout` + `docx_source` + OOXML 断言单测
- [x] M4 说明书：`manual_facts` + `manual_blocks` + `docx_manual` + 单测
- [x] M5 服务编排 + REST：`service` + `router` + `main.py` 挂载 + API 单测
- [x] M6 Agent 工具与接线：2 工具 + tool_names/bundles/permissions/profiles +
  快照与漂移守卫
- [x] M7 验证：全部单测 + ruff + 架构棘轮 + LLM_Multi 实测对照参考产物
- [ ] M8 文档与收尾：技术 §269 + 用户手册 68 章 + PR/CI 合入 +
  win7 cherry-pick

## 5. 风险评估与依赖

| 风险 | 缓解 |
|---|---|
| 800 行架构棘轮 | 各模块职责单一（每个 ≤300 行）；`router.py` 与 `service.py` 分拆 |
| py38/pydantic 1.x（win7） | 全文件 `from __future__ import annotations` + `typing.Optional/List/Dict`；`# ruff: noqa: UP006, UP007, UP035, UP045`；win7 cherry-pick 时仅 DTO 层核对 |
| 包名与 stdlib `copyright` 冲突 | 包名 `soft_copyright` |
| import-linter 层级契约 | `backend/soft_copyright` 与 `backend/patent` 同样不属任何 layer 契约；仅复用 `office.storage`/`office.path_safety` 公共函数 |
| OOXML schema 顺序（Word 修复提示） | `docx_layout` 按 ECMA-376 顺序插入 `lnNumType`/`rFonts` 等；测试以顺序表为独立 oracle 断言 |
| 大仓库扫描失控 | 单文件 2MB 上限 + 2000 文件上限 + `warnings` 显式上报 |
| 说明书草稿内容深度有限 | 事实驱动 + 响应 `warnings` 提示人工审阅；`blocks` 入参给 LLM 充实路径 |
| 并行 PR 抢占章节号 | 并入时按 main/win7 各自最新编号顺延 |

## 6. 依赖

- `python-docx`（双分支已捆绑）、`fastapi`、`pydantic`——无新增依赖；
- 复用 office 既有公共函数（`validate_workspace`、`resolve_within`、
  `validate_supported_filename`），不依赖 office 私有实现。
