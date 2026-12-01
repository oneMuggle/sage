---
name: presentation-edit-native
description: 把已有 PPTX 导入成可编辑 SVG，做文字修改、排版调整、视觉美化，再导回原生可编辑 PPTX——保留原页面结构、版式与样式。当用户说"编辑这个 PPT""改一下这份幻灯片的文字""美化这份 PPT"时使用。
license: Apache-2.0
compatibility: 需要 ppt-master 技能目录可解析且支持 roundtrip（后端 PresentationService 环境自检通过），并使用 Sage 的「SVG → 可编辑 PPT」对话框完成 PPTX 导入与导出
when_to_use: 当用户要编辑或美化一份已有的 PPTX 时使用，触发短语："编辑 PPT"、"改一下这份幻灯片的文字"、"美化这份 PPT"、"修改 PPT 排版"、"把这份 PPT 的文字改一下"
allowed-tools: read_file write_file list_dir ask_user_question
triggers: []
---

# 原生编辑与美化已有 PPTX

> 与 **ppt-making** 的分工：ppt-making 从零生成 PPTX（Office 工具面）；
> 本技能对**已有** PPTX 做文字修改、排版微调、视觉美化，走 ppt-master
> roundtrip 链路（PPTX → SVG → 编辑 → PPTX），保留原页面结构与样式。
>
> 与 **presentation-from-document** 的分工：后者把文档**转成**一套新 PPT；
> 本技能对已有 PPT 做局部编辑，不重新生成整套幻灯片。

## 触发条件

- "把这份 PPT 的标题改一下"
- "编辑这个 PPTX"
- "美化一下这份幻灯片"
- "修改 PPT 里的错别字"

## 硬门禁（必须遵守）

1. **Roundtrip 工作区优先**：所有编辑必须经过 roundtrip 工作区
   （`_roundtrip/<stem>/`），不要直接改 PPTX 文件本体。
2. **每页只改该页的 SVG**：工作区里 `authoring-svg-flat/NN.svg` 一页一文件，
   改第 3 页就只改 `03.svg`，**不要**跨页合并或拆页。
3. **文字必须用 `<text>` 元素**：编辑后的文字不许转成路径轮廓，
   转了就不可编辑，ppt-master 质量门禁会拦。
4. **不改的页不要动**：未编辑的 SVG 保持原样，导出时 ppt-master
   会自动识别为 passthrough（直接克隆源幻灯片），保真度最高。
5. **导出前刷新摘要**：改完 SVG 后，导出前由后端自动调用
   `svg_authoring_view.py --refresh-summary` 更新页清单，不要手动跳过。
6. **质量门禁不阻断但需告知用户**：导出时质量失败不阻断导出，
   但 `roundtrip.quality_gate` 反映实际状态，前端据此时提示用户修复。

## 工作流（四步）

### 1. 导入 PPTX

用户在「SVG → 可编辑 PPT」对话框的「导入 PPTX」面板上传文件：

- 后端调用 `pptx_to_svg.py --roundtrip --inheritance-mode both`；
- 产物落到工作区 `_roundtrip/<stem>/`，含：
  - `authoring-svg-flat/NN.svg`（每页一个 SVG）
  - `authoring-svg-flat/authoring_summary.json`（页清单摘要）
  - `validation/manifest.json`（结构护照）
  - `sources/<stem>.pptx`（源文件副本）
- 前端展示页清单（每页缩略图 + 文字摘要 + 元素计数）。

**页数上限 60**（`MAX_ROUNDTRIP_SLIDES`），超过报 400 让用户拆 PPT。

### 2. 审阅页清单

对话里告诉用户：

- 共 N 页
- 每页大致内容（`text_summary`）
- 各页文字/图片/表格数量（`text_elements` / `images` / `semantic_tables`）

让用户指定要改哪几页，并明确要改什么（文字替换 / 排版调整 / 视觉美化）。

### 3. 编辑 SVG

按用户要求改对应页的 SVG：

```
read_file(_roundtrip/<stem>/authoring-svg-flat/03.svg)
```

编辑时注意：

- **保留 `xmlns`、`viewBox`、`width`/`height`** 等根属性；
- **保留 `data-pptx-*` 属性**（ppt-master 用来做元素映射）；
- **不要改 `<defs>`**（渐变/字体定义）除非用户明确要求；
- **文字替换**：直接改 `<text>` 元素的文本内容，保留 font-size/fill 等样式；
- **排版微调**：可以调整 `x`/`y`/`transform`，但不要改变 `<g>` 层级结构；
- **视觉美化**：可以改 `fill`/`stroke`/`opacity`，可以新增装饰元素。

每改完一页，写回原路径：

```
write_file(_roundtrip/<stem>/authoring-svg-flat/03.svg, edited_content)
```

### 4. 导出

用户在对话框点「导出 PPTX」：

- 后端依次调用：
  1. `svg_authoring_view.py --refresh-summary`（刷新页清单）；
  2. `svg_quality_checker.py --roundtrip --json`（质量检查）；
  3. `svg_to_pptx.py --roundtrip`（导出 PPTX）。
- 导出回执含：`output_pages` / `passthrough` / `cloned_passthrough` / `patched` / `rebuilt`。
  - `passthrough` 大 = 大部分页原样克隆，保真度高；
  - `rebuilt` = 被重新构建的页（编辑过的）；
- 一致性校验：`unchanged_pages_verified=true` 表示未改动页与源 PPT 一致。
- 产物落到工作区根目录（用户指定的文件名）。

对话里告诉用户：导出成功/失败、改了几页、质量状态、产物路径。

## 不做的事（YAGNI）

- ❌ 不直接改 PPTX 二进制文件（走 roundtrip 链路）
- ❌ 不在 roundtrip 外重建整套幻灯片（那走 ppt-making 或 presentation-from-document）
- ❌ 不改 `sources/` 下的源 PPTX（只读参照）
- ❌ 不把文字转成 SVG 路径轮廓（转了不可编辑）
- ❌ 不跳过 refresh-summary 步骤（会导致导出摘要过期）
- ❌ 不替用户决定改什么（编辑内容由用户指定）
- ❌ 不做 AI 自动美化（由用户指示具体修改）

## 失败场景与处理

| 场景 | 处理 |
|------|------|
| PPTX 页数 > 60 | 告诉用户"超过 60 页上限，请拆分后重试" |
| 导入后页清单为空 | 告诉用户"PPTX 可能为扫描件或图片型，暂不支持" |
| 编辑后质量门禁 failed | 告诉用户"导出完成但有排版问题，建议检查第 N 页" |
| `unchanged_pages_verified=false` | 告诉用户"一致性校验未通过，未改动的页可能与原 PPT 不一致，建议检查" |
| roundtrip 导出失败 | 告诉用户错误信息，建议检查工作区完整性后重试 |
