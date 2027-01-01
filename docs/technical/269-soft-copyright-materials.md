# 269 — 软著材料自动生成（`soft_copyright` 域 + REST + Agent 工具）

> 关联：技术 §177（Word 版式控制与模板填充 P0）。历史：2026-11-26 曾用独立脚本（`软著/_build/`）以 LLM_Multi 为样例手工跑通软著材料（源代码文档 + 用户说明书 + 合作协议），本章把「从程序代码一键生成软著材料」产品化进 Sage 后端。
> 交付：分支 `feat/soft-copyright-materials`（PR 号合并时回填）。**无新迁移**、**无新增依赖**（python-docx / fastapi / pydantic 均为既有）。

## 1. 背景

软著（计算机软件著作权登记）申请材料的核心两份产物是**源程序文档**与**用户说明书**，官方格式约束明确：

- 源程序文档：前 30 页 + 后 30 页（每页 ≥50 行），连续行号，页眉写「软件名称 + 第 X 页 共 Y 页」；
- 用户说明书：封面（软件名 42pt / 「用户说明书」48pt）+ 正文章节（h1 16pt / h2 14pt / 正文 12pt 宋体首行缩进 2 字符）。

此前该流程只在 `软著/_build/` 独立脚本里跑通过，Sage 内 `research_project.models.OutputType.SOFTWARE_COPYRIGHT` 仅有枚举值，没有任何源码遍历 / 代码清单 / 说明书草稿实现。本章新增 `backend/soft_copyright/` 域（包名避开 stdlib `copyright`），实现确定性扫描 + 两份 docx 生成，并暴露 REST API 与 2 个 Agent 工具（对话式即可触发）；不做前端 UI（沿用 patent 线后端先行的先例）。

## 2. 改动

### 2.1 源码扫描与清单规划（`source_collector.py` / `listing_planner.py`）

- `collect_source_lines()`：在工作区内排序遍历（确定性输出），默认排除 `__pycache__/.git/node_modules/dist/build/.venv/venv/.idea/.vscode/.mypy_cache/.pytest_cache`；默认扩展名 `("py",)` 可传 `extensions` 覆盖；解码 `utf-8` → `gbk`（`errors="replace"` 兜底），逐行 `rstrip()`；
- 围栏：单文件 > 2MB（`MAX_FILE_BYTES`）跳过、总文件数上限 2000（`MAX_FILES`）超出截断，均写入 `warnings` 显式上报；
- `plan_listing()`：单侧容量 `side = lines_per_page × pages_per_side`（默认 50×30=1500），总容量 `2 × side`（3000）；`total <= 2×side` → 全量；否则 `[:side] + [-side:]`（头部 1500 + 尾部 1500），返回 `ListingPlan`（选中行、头/尾行数、页数估算、`truncated` 标记）。

### 2.2 源程序文档（`docx_layout.py` / `docx_source.py`）

- `docx_layout.py`：OOXML 版式工具（移植自已验证的参考脚本 `docx_utils.py`）——A4 页面设置、页面网格（`linePitch=312`）、连续行号 `w:lnNumType countBy=1 restart=continuous`（**按 `w:sectPr` schema 顺序插入**：`pgMar` 之后、`cols`/`docGrid` 之前，避免 Word 修复提示）、页眉 PAGE/NUMPAGES 域 + 右制表位 14.66cm、字体 / outlineLvl / 保存前 `w:updateFields=true`；
- `docx_source.py`：封面（软件名 42pt 居中 → 「源代码」48pt）→ `add_section(NEW_PAGE)` → 行号节 → 逐行代码段落（Times New Roman 10.5pt 固定行距 14pt）→ 保存。第 2 节继承第 1 节页眉（link-to-previous）。

### 2.3 用户说明书（`manual_facts.py` / `manual_blocks.py` / `docx_manual.py`）

- `manual_facts.py`：项目事实提取——README 摘要、入口点、依赖（requirements.txt / package.json / pyproject）、模块 docstring、代码量统计；
- `manual_blocks.py`：块模型 `{kind: "h1"|"h2"|"b"|"p", text}`（上限 5000 块、单块 ≤ 10000 字符）+ `build_draft_blocks(facts)` 事实驱动五章草稿（1 引言 / 2 系统概述 / 3 系统安装 / 4 软件功能 / 5 技术支持）；事实不足处用中性通用表述并回报 `warnings` 提示人工审阅；`blocks` 入参可整体覆盖草稿（供 LLM 撰写充实内容的路径）；
- `docx_manual.py`：封面（42pt/48pt）+ 块渲染（h1/h2 outlineLvl 0/1、正文 12pt 宋体首行缩进 480 twips / 段后 156 twips、页眉同源代码文档）。

### 2.4 服务编排与 REST（`service.py` / `router.py` / `main.py`）

- `service.py`（契约「永不静默失败」）：
  - `scan_project(workspace_path, *, sub_dir=None, extensions=None)` → `{"stats", "facts"}`；
  - `generate_materials(workspace_path, *, software_name, version=None, output_dir=None, sub_dir=None, extensions=None, include_source=True, include_manual=True, lines_per_page=50, pages_per_side=30, blocks=None, overwrite=False)` → `{"source", "manual", "stats", "warnings"}`；
  - `generate_manual(...)` → 仅说明书（LLM 充实内容路径）；
  - `OutputTargetExistsError(ValueError)`：目标已存在且 `overwrite=False`；
  - 输出安全：`validate_workspace`（存在且是目录）→ 输出目录经 `resolve_within(workspace, ...)` 锁定在工作区内（默认 `<workspace>/soft_copyright/`，`DEFAULT_OUTPUT_SUBDIR`）→ 文件名走 `validate_supported_filename` 口径 → 临时文件 + `os.replace` 原子落盘；
  - 产物文件名：`{full_name}_源代码.docx` / `{full_name}_用户说明书.docx`，`full_name = software_name + (version or "")`。
- `router.py`：prefix `/api/v1/soft-copyright`，3 个 POST（薄 DTO + 纯函数）：

| 端点 | 请求 → 响应 |
|---|---|
| `POST /api/v1/soft-copyright/scan` | `{workspace_path, sub_dir?, extensions?}` → `{stats, facts}` |
| `POST /api/v1/soft-copyright/generate` | `{workspace_path, software_name, version?, output_dir?, sub_dir?, extensions?, include_source?, include_manual?, lines_per_page?, pages_per_side?, blocks?, overwrite?}` → `{source?, manual?, stats, warnings}` |
| `POST /api/v1/soft-copyright/manual/generate` | `{workspace_path, software_name, version?, output_dir?, blocks?, overwrite?}` → 仅说明书路径 |

- `main.py`：`include_router(create_soft_copyright_router())`。

### 2.5 Agent 工具与接线（`tools/soft_copyright_tool.py`）

- `software_copyright_scan`（`READ`，`requires_tool_context=False`）：参数 `workspace_path`（必填，绝对路径 + `_enforce_workspace` 校验）、`sub_dir`、`extensions`；返回扫描统计 + 事实底座；
- `software_copyright_generate`（`WRITE_LOCAL`）：参数 `workspace_path` / `software_name`（必填）、`version`、`output_dir`、`sub_dir`、`extensions`、`include_source`、`include_manual`、`lines_per_page`、`pages_per_side`、`blocks`、`overwrite`；异常统一收敛为 `ToolResult(success=False, error=...)`；成功后经既有 artifact 机制登记两份产物；
- 接线：`domain/tool_names.py` 新增 `SOFT_COPYRIGHT_TOOLS` 组并入 `ALL_BUILTIN_TOOL_NAMES`；`tools/tool_bundles.py` 新 bundle `soft_copyright`（`_install_soft_copyright`，注册顺序 scan → generate）；`tools/permissions.py` 能力两行（scan=READ / generate=WRITE）+ `_BOUNDARY_SPECS`（generate 的 `workspace_path`/`output_dir`）；`agents/profiles.py` `_PRIMARY_SEED_TOOLS` 挂入（coordinator-only，与 `GOAL_TOOLS`/`LITERATURE_TOOLS` 同模式，不进任何专家能力包）；两工具为 eager（不进 `DEFAULT_DEFERRED_GROUPS`）。

## 3. 测试与门禁

- 新增 `backend/tests/unit/soft_copyright/`（9 个测试文件，117 例）：`test_source_collector.py` / `test_listing_planner.py` / `test_docx_source.py` / `test_manual_facts.py` / `test_manual_blocks.py` / `test_docx_manual.py` / `test_service.py` / `test_router.py` / `test_soft_copyright_tool.py`；
- 漂移守卫同步：`test_tool_bundles_parity.py`（`_EXPECTED_ONLINE`/`_EXPECTED_SCHEMA_NAMES` 143、bundle 名表 + focus 77 工具 + headless 41 bundle）/ `test_risk.py`（scan READ / generate WRITE_LOCAL）/ `test_specialist_tool_packs_drift.py`（`_INTENTIONALLY_UNPACKED` 两条）/ `test_tool_capabilities.py`（动态覆盖守卫自动通过）；
- ruff 干净；architecture-check 通过（main 基线棘轮：profiles 1335→1341、main.py 2394→2400、permissions 964→970）；
- **LLM_Multi 实测**（对照 `/home/fz/project/软著/LLM_Multi_版式控制版/` 参考产物）：63 个 py 文件 / 13337 行 → 截断头尾各 1500 行 = 60 页；源代码 docx 总段数 3021 == 参考 3021、页眉文本一致、`lnNumType countBy=1 restart=continuous` + 页眉 PAGE/NUMPAGES 域 + `updateFields=true` 逐项一致；说明书五章结构一致（草稿正文深度低于参考的人工/模板内容，属设计内预期，可用 `blocks` 补足）。

## 4. 已知限制与后续

- 说明书草稿为事实驱动，内容深度有限——响应 `warnings` 提示人工审阅；LLM 富内容路径为 `blocks` / `POST /manual/generate`；
- 默认只扫 `.py`，其他语言项目传 `extensions`；
- 参考脚本的第三份产物「合作开发协议」不在本能力范围；
- 无前端 UI（后端先行，UI 入口留作后续）；
- 并入 win7 分支（py3.8 + pydantic 1.x）按 cherry-pick + 兼容性实测流程同步。
