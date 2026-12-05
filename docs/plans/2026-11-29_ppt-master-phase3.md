# ppt-master Phase 3：动画转场 / 音频旁白 / 图片转 PPT / 编辑美化 —— 总方案

> 状态：设计评审中（未开始实现）
> 关联：Phase 1（SVG→原生 PPTX 工程层）、Phase 2（模板库）已完成；技术手册 main `docs/technical/181-ppt-master-integration.md` / win7 `docs/technical/185-ppt-master-integration.md`。

## 1. 背景与目标

Phase 1 建立了「SVG → 质量门禁 → 原生可编辑 PPTX」的确定性工程层，Phase 2 补上了模板库。ppt-master 技能还有四项能力未接入：

| 子项 | 能力 | 技能侧形态 |
|---|---|---|
| P3.1 | 页面转场、自动换片、对象动画、演讲者备注 | `svg_to_pptx.py` 参数 |
| P3.2 | 逐页音频旁白（TTS）、按旁白时长自动换片 | `notes_to_audio.py` + `svg_to_pptx.py` 旁白参数 |
| P3.3 | 图片（截图/渲染页）还原为分层可编辑 PPTX | Image to PPTX profile（Quick-only） |
| P3.4 | 保留原生设计的编辑（Edit Native）／内容 1:1 重排版（Beautify） | `pptx_to_svg.py --roundtrip` + 对应路线 |

**核心分层原则**：按「是否需要 AI 逐页判断」拆成两种接入形态，而不是硬做四个大对话框。

- **参数层（UI 直连确定性脚本）**：P3.1、P3.2。纯参数与后处理，无 AI 判断，可确定性验证，适合在现有 `PresentationDialog` 里加折叠面板。
- **创作层（对话驱动，Agent + 技能工作区）**：P3.3、P3.4。核心是逐页视觉判读、重排与改写，属于 AI 创作；塞进表单会变成不可维护的巨型 UI，且无法保证质量。这类能力以 Sage 技能规程（skill-like markdown）+ 既有编排引擎驱动，Sage 只提供文件工作区与导出服务。

## 2. 总体架构

| 能力 | 技能侧入口 | Sage 侧接入点 | 形态 |
|---|---|---|---|
| P3.1 | `svg_to_pptx.py -t/--transition-duration/--auto-advance/--with-notes` | `PptMasterAdapter.convert_to_pptx` 参数扩展 → `PresentationService` → `/presentation/render-svgs` 新字段 → Dialog「动效」面板 | 参数层 |
| P3.2 | `notes/*.md` + `notes_to_audio.py` + `svg_to_pptx.py --narration-audio-dir/--use-narration-timings` | 新增 `PptMasterAdapter.synthesize_narration` → 服务编排 → Dialog 每页备注 | 参数层 |
| P3.3 | Image to PPTX profile | Agent 工作区（聊天上传图片 → 拆页 → 手写 SVG）→ 复用 `render-svgs` 导出 | 创作层 |
| P3.4 | Edit Native route / Beautify profile | 新增 roundtrip 导入/导出服务 + Agent 规程 | 创作层 |

**默认行为不变**：不传新字段时，P3.1/P3.2 的导出结果与 Phase 1/2 完全一致（不得隐式改变默认转场/备注行为）。

## 3. P3.1 动画与转场（参数层）

### 3.1 契约

`RenderSvgRequest` 增加可选 `motion`：

```json
{
  "motion": {
    "transition": "fade",
    "transition_duration": 0.4,
    "auto_advance": 3.0,
    "animate_elements": false,
    "notes": ["第 1 页备注", "第 2 页备注"]
  }
}
```

- `transition`：枚举取常用子集（`none / fade / push / wipe / split / morph / cut / zoom`），服务端白名单校验，非法值 400。
- `transition_duration`：0.1–3.0 秒。
- `auto_advance`：`null` = 手动换片；数值 = 每页秒数（P3.2 启用旁白时禁用此项，改由旁白时长驱动）。
- `animate_elements`：对象动画开关，映射为 `-a auto`。M5 spike 已实测：`quick-generate` 扁平导出下，含顶层 `<g id>` 分组的 SVG 会产出 `<p:timing>`（`p:animEffect` + entr 预设，默认 0.5s 级联）；不带 `-a` 则无任何 timing → 支持，进 v1 主路径（UI 提供复选框）。
- `notes`：与 `svg_slides` 等长；非空时给 convert 传 `--with-notes`（Quick 模式下备注默认关闭，必须显式开启）。

### 3.2 实现要点

1. `ppt_master_adapter.convert_to_pptx(project_dir, output_path, *, motion=None)`：仅组装 argv，不解析业务。转场/时长/自动换片直接映射；`motion.notes` 由服务层写入 `notes/NN.md`（stem 与 `svg_output/NN.svg` 对齐）。
2. `presentation_service.render_from_svgs(..., motion=None)`：在 `_render_project_core` 的质量门禁之后、convert 之前写 notes 文件；结果 `RenderResult` 增加 `motion_applied: dict`（实际生效参数）。
3. `presentation_routes.py`：Pydantic 模型兼容 v1/v2（沿用现有写法）；非法枚举返回 400。
4. 前端 `PresentationDialog`：新增可折叠「动效与备注」区（转场下拉 + 时长 + 自动换片 + 每页备注 textarea 列表）；仅在用户改动时才带 `motion` 字段，保住既有测试的精确 `toHaveBeenCalledWith`。

### 3.3 里程碑

- [x] M1：adapter 参数扩展 + 单测（argv 组装、非法参数拒绝）
- [x] M2：service/route 透传 + 单测（默认行为不变、notes 落盘）
- [x] M3：Dialog 动效面板 + 备注编辑 + 前端测试
- [x] M4：真机冒烟（程序化导出验证：`p:transition p14:dur="600" advTm="2000"` + `<p:timing>` 对象动画 + `notesSlide1.xml` 备注文本均落盘）
- [x] M5（探针）：对象动画 spike（1 页含 `<g id>` 的 SVG + `-a auto`），结论：支持 → `animate_elements` 映射 `-a auto` 并开放 UI 复选框

**P3.1 交付**（2026-11-29）：main PR #3374（squash `0af0f3af2`，CI run 46218103651 All Checks pass）+ win7 PR #3375（squash `ae06b1243`，CI run 46219098677 All Checks pass，含 py38 兼容修复 `typing.List`/`typing.Tuple` + `check_py38_compat.py` 0 违规）；后端测试 main 94 / win7 94（win7 2 个跳过：`test_check_environment_ok` + real smoke on py38），前端 18；P3.1 内容并入技术手册 181/185 与用户手册 64/65（P3.2–P3.4 未完成，本计划文档保留至 Phase 3 全部完成后再删除）。

## 4. P3.2 音频旁白（参数层）

### 4.1 契约

在 P3.1 的 `notes` 基础上增加 `narration`：

```json
{
  "narration": {
    "provider": "edge",
    "voice": "zh-CN-XiaoxiaoNeural",
    "rate": "+0%",
    "auto_advance_by_audio": true
  }
}
```

- v1 仅支持 `edge`（默认后端，无密钥、中文质量稳定）。其余 provider 留接口不开放。
- 旁白稿 = 每页 notes 原文（逐字朗读；`#` 标题行被技能跳过）。
- 触发条件：`narration` 存在时必须每页都有 notes，否则 400（技能会以 exit 2 拒绝部分音频）。

### 4.2 实现要点

1. `PptMasterAdapter.synthesize_narration(project_dir, *, voice, rate, timeout_s=600)`：调用 `notes_to_audio.py <project> --voice ... --rate=...`；解析 `audio/manifest.json` 校验页数与格式。
2. `convert_to_pptx(..., narration_audio_dir=project/audio, use_narration_timings=(auto_advance_by_audio))`；输出文件名沿用技能约定（`_narrated` 后缀），服务层负责最终重命名为用户指定的 filename。
3. 超时与规模：现有 adapter 默认 180s 不够，旁白单独超时；单次请求页数上限（建议 ≤30 页），超限返回明确错误。路由保持同步 + 前端 Task Center 进度提示；若真机发现阻塞明显，再升级为异步任务 + 轮询（不预做）。
4. 依赖：`edge-tts>=7.3.1` 加入 `backend/requirements.txt`；win7 分支单独加入 `backend/requirements-py38.txt`（py38 dry-run 已确认可安装）。
5. 可用性探测：`/presentation/environment` 增加 `narration_ready`（能 import edge_tts；外网可达性不做预探测，失败时返回具体错误）。

### 4.3 里程碑

- [ ] M1：依赖加入 main 环境与 requirements；environment 探测
- [ ] M2：adapter `synthesize_narration` + manifest 解析 + 单测（mock subprocess）
- [ ] M3：服务编排（notes → 音频 → 带旁白导出）+ route 字段 + 测试
- [ ] M4：Dialog 旁白开关 / 音色（zh-CN 常用 4 个）/ 语速 / 按音频自动换片
- [ ] M5：真机冒烟（3 页中文旁白 → 带音频 PPTX → 自动换片）

## 5. P3.3 图片转 PPT（创作层，对话驱动）

### 5.1 技能侧硬约束（必须尊重）

- Quick-only，跳过 Strategist/确认 UI/模板；输出固定 flat。
- 主 agent 必须能「看图」，逐页检查。
- 完整 profile 要求文本去除/图层生成走 reference-image 编辑（OpenAI/Gemini）；本机不可用则图层为 `Needs-Manual` 并阻断导出。

### 5.2 Sage 现状与缺口

- 视觉：已有视觉 LLM 与 OCR 能力，可读页内文字与布局。
- 图像生成：`generate_image` 仅文生图，**不支持 reference image** → 技能 profile 的 B 方案（参考图重绘）暂缺。

### 5.3 方案（推荐 A，B 单独立项）

- **A（v1，推荐）**：图片 → 视觉 LLM 逐页手写 SVG（文字用原生文本、几何用原生形状、复杂图片作为整页背景层或独立 `<image>` 图层）→ 复用现有质量门禁与 `render-svgs` 导出。零新依赖，可编辑文字与形状达标；复杂主体抠图能力有限，属已知边界。
- **B（后续）**：补齐 reference-image 编辑能力（OpenAI images/edits 等）后完整实现技能 profile 的图层重建。需单独立项评估端点支持与费用。

### 5.4 接入形态

对话驱动：用户上传截图/渲染页 → Agent 依据规程拆页（单图多页取网格/边界，歧义则询问）→ 逐页重建 SVG → 调 `render-svgs` 导出。需要一份 Sage 侧技能规程（拆页顺序、文字保真、图层约定、禁止改写文案）。

### 5.5 里程碑

- [ ] M1：能力 spike（2–3 张真实截图手写 SVG → 质量门禁通过率与观感评估）
- [ ] M2：技能规程文档（skill-like markdown）+ 附件图片路径约定
- [ ] M3：导出复用 `render-svgs`（多页、可编辑文字）
- [ ] M4：真机端到端（3 页截图 → 可编辑 PPTX）

## 6. P3.4 编辑 / 美化（创作层，对话驱动）

### 6.1 两条技能路线

| 意图 | 路线 | 导出 |
|---|---|---|
| 保留原生设计：改选中页、加备注/旁白/动效、页序调整 | Edit Native（`pptx_to_svg.py --roundtrip`） | `svg_to_pptx.py --roundtrip`，未改页字节级还原 |
| 内容 1:1 冻结、重排版视觉 | Beautify profile | 生成新 SVG → 常规导出 |

### 6.2 Sage 接入

1. **roundtrip 服务（新）**：上传 PPTX → `pptx_to_svg.py --roundtrip --inheritance-mode both` → 解析 `authoring_summary.json` 返回页清单（缩略信息、可复用标记）→ Agent 编辑 `authoring-svg-flat/slide_NN.svg` / `notes/slide_NN.md` → `svg_to_pptx.py --roundtrip -o ...` 导出。
2. **质量校验差异**：roundtrip 模式不走 `--quick-generate` 质量门禁；验收改为「未改页面在输出中字节/语义不变」，并读取导出报告。
3. **Beautify**：`import-sources` + `ppt_to_md` 冻结内容 → 走 Generate 管线重排版；内容逐字校验（源文本集合 = 输出文本集合）。
4. **限制**：上传 ≤50MB、≤60 页；roundtrip 工作区放临时目录并清理。

### 6.3 里程碑

- [ ] M1：roundtrip 导入/导出服务 + 路由 + 单测（页清单、未改页一致性）
- [ ] M2：Agent 规程（页选择、notes/narration/motion overlay、改写边界）
- [ ] M3：上传与页清单 UI（聊天附件或 Dialog 二选一，倾向聊天驱动）
- [ ] M4：Beautify 入口（复用 Generate 管线 + 内容冻结校验）
- [ ] M5：真机端到端（模板填充 10 页；改写 3 页；未改页一致）

## 7. 实施顺序与依赖

```
P3.1（含 notes 数据结构 + 转场）
  └─ P3.2（复用 notes，加 TTS 与音频换片）
P3.3 spike（独立，可与 P3.1/P3.2 并行）
P3.4（roundtrip 服务，工作量最大，最后）
```

每个子项独立 PR，成对提交 main + release/win7；全部完成后把内容并入技术手册 181/185 与用户手册 64/65，删除本计划文档。

## 8. 双分支（win7 / py38）策略

- P3.1/P3.2 代码在 main 实现并验证后 cherry-pick 到 win7：
  - Pydantic v1 模型写法、禁用 `list[str]` / `X | None` 等 3.10 语法；
  - `requirements-py38.txt` 单独加入 `edge-tts`（与 main 版本不必完全一致，需实测）；
  - win7 默认 OFFLINE 网络策略 → 旁白必须提示需显式切 online，失败时降级为「仅备注」。
- P3.3/P3.4 以「技能规程 + 后端服务」为主，同样双分支；win7 需验证视觉/OCR 与网络差异。
- 禁止跨分支直接合并依赖变更；win7 专属兼容修复不回灌 main。

## 9. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| `quick-generate` 下对象动画支持度未验证 | P3.1 高级项失败 | spike 先行；不达标则只保留转场/自动换片 |
| edge-tts 依赖外网；win7 默认气隔 | P3.2 win7 不可用 | 环境探测 + 明确错误；win7 引导切 online；失败降级为仅备注 |
| TTS / 大批量转换请求耗时长 | 请求超时、UI 卡顿 | 独立超时 + 页数上限 + Task Center 进度；必要时再改异步 |
| 图片转 PPT 缺 reference-image 能力 | P3.3 完整度受限 | v1 用视觉 LLM 手写 SVG；B 方案单独立项 |
| roundtrip 校验体系与质量门禁不同 | P3.4 验收口径易漂移 | 「未改页不变」+ 导出报告双校验 |
| 大文件/超页数 | 内存与耗时异常 | 上传与页数上限，明确错误信息 |

## 10. 验收标准

- **P3.1**：不传 `motion` 时产物与当前版本一致；选择转场 + 自动换片 + 备注后，PowerPoint 中可播放且备注可见。
- **P3.2**：每页有旁白音频，按音频时长自动换片；缺 notes 时返回 400 而非半成品；win7 不可用时给出可操作提示。
- **P3.3**：3 页截图还原为文字可编辑的 PPTX，文案与源图逐字一致。
- **P3.4**：改写 3 页后，未改页面视觉与源一致（字节/语义校验通过）；Beautify 输出文本集合与源完全一致。

## 11. 涉及文件（预估）

- 后端：`backend/services/presentation_service.py`、`backend/services/ppt_master_adapter.py`、`backend/api/presentation_routes.py`、新增 `backend/services/presentation_roundtrip_service.py`、`backend/requirements.txt`（win7：`backend/requirements-py38.txt`）
- 前端：`src/shared/api/presentationApi.ts`、`src/features/presentation/PresentationDialog.tsx`（+ 动效/旁白子组件）
- 技能规程：`docs/technical/` 新增章节或 `~/.sage/skills/` 下 Sage 侧规程（P3.3/P3.4）
- 测试：`backend/tests/presentation/*`、`src/features/presentation/__tests__/*`
