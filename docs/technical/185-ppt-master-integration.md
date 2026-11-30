# PPT Master 集成（SVG → 原生可编辑 PPTX）

> 2026-11-28 新增（win7 移植版），同日并入 Phase 2 模板系统；2026-11-29 并入 Phase 3 首批（P3.1）动效与演讲者备注，以及 P3.2 音频旁白。把 ppt-master 技能的确定性工程层（SVG 质量门禁 + SVG → DrawingML 转换）接入 Sage，作为 Office 工作台的「SVG → 可编辑 PPT」能力。Phase 1 为后端服务与前端对话框；Phase 2 增加模板库（索引 / 管理 API / 选择器 / 转换前安装）；P3.1 增加转场、自动换片、对象动画与备注；P3.2 用 edge-tts 把每页备注合成为音频并按音频时长自动换片。不含 AI 创作（见文末路线图）。
## 背景与目标

Sage 的 Office 工作台已经覆盖 Word / Excel / 文档解析，但缺少演示文稿的「可编辑」产出——用截图或位图拼出的 PPT 无法在 PowerPoint 里改字改色。ppt-master 提供了一条确定性链路：把一组 SVG 幻灯片经过质量门禁后，转换为**原生可编辑**的 DrawingML PPTX（文字是文本框、形状是形状）。

集成的目标是把这条链路变成 Sage 的本地能力：

- 对话或智能体产出的 SVG，用户可以直接在桌面端转成可编辑 PPTX；
- 转换前强制执行质量门禁，阻塞问题存在时**不产出文件**，让用户修复后重试；
- 不捆绑 ppt-master 源码，原位调用官方技能目录（原因见下）。

## 架构

采用「后端服务化」方案：前端只负责收集 SVG 与展示结果，全部工程转换在后端子进程中完成。

| 组件 | 文件 | 职责 |
|------|------|------|
| 编排服务 | `backend/services/presentation_service.py` | 组装临时项目、先质量门禁后转换、归一化结果 |
| 适配器 | `backend/services/ppt_master_adapter.py` | 定位技能目录、子进程调用 `attribution_guard.py` / `apply_template.py` / `svg_quality_checker.py` / `svg_to_pptx.py` |
| 模板注册表 | `backend/services/presentation_template_registry.py` | 扫描技能目录四类模板落 SQLite（v23），把 kind:id 解析为可信根路径 |
| API 路由 | `backend/api/presentation_routes.py` | `/api/v1/presentation/*` 三个端点、workspace 与产物路径校验 |
| 前端对话框 | `src/features/presentation/PresentationDialog.tsx`、`QualityReport.tsx` | SVG 导入/粘贴、页序调整、质量报告展示、任务中心登记 |
| API 客户端 | `src/shared/api/presentationApi.ts` | 认证传输（`backendRequest`），禁止裸 `fetch` |

### 为什么原位调用而不是拷贝脚本

ppt-master 的 `scripts/attribution_guard.py` 会**相对技能根目录**校验 `SKILL.md` 元数据、`LICENSE` 的 sha256、`SPONSORS` 文件以及各闸门脚本。把脚本拷进 Sage 仓库会让守卫失败（非零退出），脚本随后拒绝运行。因此适配器必须指向一份完整的官方技能目录（含 `scripts/` 与 `SKILL.md`），通过 `subprocess` 调用，**禁止拷贝**。

技能根解析优先级：

1. `PptMasterAdapter(skill_root=...)` 显式参数；
2. 环境变量 `SAGE_PPT_MASTER_ROOT`；
3. 默认位置 `~/project/ppt-master/skills/ppt-master`、`/opt/agent-skills/ppt-master`。

环境变量/默认位置既可以指向技能目录本身，也可以指向其上层仓库根——每个候选会再尝试追加 `skills/ppt-master`，只要目录内存在 `scripts/attribution_guard.py` 即命中。

调用解释器优先取 `SAGE_PPT_MASTER_PYTHON`，否则用当前后端进程的 `sys.executable`。

## 数据流

### render-svgs（一组 SVG 字符串 → PPTX）

```
入参 svg_slides[]（按顺序，每项一页）+ 可选 template_ids[]（kind:id）
  -> 写入临时项目 <work>/proj/svg_output/NN.svg（NN 从 01 起）
  -> template_ids 非空 ? apply_template.py <proj> --root <r1> [--root <r2>]… --skip-validation
       安装回执落在 <proj>/template_install.json
  -> svg_quality_checker.py --quick-generate --canonical-authoring --stage final --json
       报告固定落在 <proj>/validation/svg_quality_report.json
  -> blocking.count > 0 ? 中止，不转换
  -> motion 含非空备注 ? 写 <proj>/notes/NN.md（与页号对齐，空白条目跳过）
  -> svg_to_pptx.py --quick-generate -o <output.pptx> [动效参数…]
  -> 返回 {success, output_path, quality_passed, blocking_errors, warnings, summary, message,
          templates_applied, motion_applied}
```

临时目录在请求结束后删除（`finally` 中 `shutil.rmtree`），产物按调用方给定的 `workspace_path/filename` 写出。

### render-project（已有 ppt-master 项目目录 → PPTX）

对已经存在的 ppt-master 项目目录（必须含 `svg_output/`）执行同样的「质量门禁 → 转换」，适用于高级用户手工准备项目的场景。

## 模板系统（Phase 2）

ppt-master 提供四类正交模板：`brand`（品牌）/ `style`（风格）/ `layout`（版式）/ `deck`（整套），分别存放在技能目录 `templates/<kind_dir>/<id>/`。Phase 2 将其索引为本地库，并在转换前按需安装。

### SQLite 表（迁移 v23）

表 `presentation_templates`，主键 `(kind, template_id)`：

| 列 | 说明 |
|----|------|
| `kind` | `brand` / `style` / `layout` / `deck`（CHECK 约束） |
| `template_id` | 模板 ID（即目录名；索引与 design spec 均无 name 字段，展示名即 template_id） |
| `name` / `summary` | 展示名与摘要（来自 `<kind_dir>_index.json`） |
| `primary_color` / `canvas_format` / `page_count` | 品牌色、画布规格、页数（可为空） |
| `page_types` | JSON 数组（如 `["hero_full", …]`） |
| `root_path` | 模板根绝对路径（`templates/<kind_dir>/<id>`） |
| `updated_at` | ISO 时间戳 |

附 `kind` 索引。迁移幂等（`CREATE TABLE IF NOT EXISTS`），注册进 `MIGRATIONS`；win7 的迁移文件带 `# ruff: noqa: UP006, UP007, UP035, UP045` 以兼容 py38。

### 扫描与解析

`PresentationTemplateRegistry`（`backend/services/presentation_template_registry.py`）：

- `refresh()`：清空全表后单事务重写（简单可收敛），返回条数；
- `list_templates(kind=None)`：查询，可按类过滤；
- `ensure_fresh()`：列表为空时惰性扫描；
- `resolve_roots(template_ids)`：把客户端提交的 `kind:id` 解析为**可信库内**根路径——客户端只传选择而非路径，避免任意路径安装；未知 ID 或同类多于一个返回 400。

扫描规则：每类依次扫描内置层 `templates/<kind_dir>/` 与可选用户层 `templates/local/<kind_dir>/`，读取 `<kind_dir>_index.json` 作为摘要/品牌色/画布/页类型权威；用户层同名条目覆盖内置层；条目缺少 `templates/design_spec.md` 时跳过并记日志。技能目录缺失时列表端点返回 `available=false`（而非 500）。

### 转换前安装

渲染请求携带 `template_ids` 时，服务端在**质量门禁之前**调用：

```
apply_template.py <proj> --root <r1> [--root <r2>]… --skip-validation
```

- 每类最多一个 root，可重复 `--root`；
- `--skip-validation` 跳过模板自身 SVG 的重复校验（内置库随技能发布即已校验，避免每次渲染多跑一轮质量检查）；
- 生成 `<proj>/template_install.json` 安装回执（`active_roster` / `files` / `installed_specs` / `roots` / `selection_sha256` 等）；
- 安装失败则本次渲染失败，错误信息带 stderr。

未携带 `template_ids` 时行为与 Phase 1 完全一致（向后兼容）；`templates_applied` 在各结果路径都会回传。

### 结构化提示（不阻断）

Quick 导出的结构化模式是「全有或全无」：所有页面须携带 `data-pptx-master` / `data-pptx-layout` 等元数据，混入普通扁平 SVG 会报错。选择版式（`layout`）/整套（`deck`）但页面均无 `data-pptx-layout` 时：

- 服务端往 `warnings` 追加一条中文提示（输出仍按扁平导出，不阻断）；
- 前端在对话框内同步显示内联提示。

品牌/风格模板不改变扁平导出的视觉，只在结构化/按模板创作的页面中生效；界面已如实说明，避免「选了没效果」的误解。

## 动效与演讲者备注（P3.1）

Phase 3 首批（P3.1）在 `render-svgs` 请求上增加可选 `motion` 对象。**缺省（或 `motion` 为空对象）时行为与 Phase 1/2 完全一致**——不写备注、不加任何动效参数，适配器有单测把默认 argv 精确锁定为 `[<proj>, --quick-generate, -o, <out>]`。

| 字段 | 类型 | 语义 | 映射到技能 CLI |
|------|------|------|----------------|
| `transition` | string | 转场效果 | `-t <value>` |
| `transition_duration` | number | 转场时长（秒） | `--transition-duration <seconds>` |
| `auto_advance` | number / null | 自动换片秒数；缺省或 null 为手动换片 | `--auto-advance <seconds>` |
| `animate_elements` | bool | 为顶层 `<g id>` 分组生成原生进场动画 | `-a auto` |
| `notes` | string[] | 每页演讲者备注，长度必须等于 `svg_slides` | `--with-notes`（正文由服务层落盘） |

校验与错误（非法输入抛 `ValueError`，端点统一转 400）：

- 转场白名单：`none` / `fade` / `push` / `wipe` / `split` / `morph` / `cut` / `zoom`，其余值拒绝；
- `transition_duration` 只接受 0.1–3.0 秒；
- `auto_advance` 必须大于 0；
- `notes` 条数不等于页数时拒绝，错误信息同时给出两个数字。

备注落盘发生在**质量门禁通过之后、转换之前**，写入 `<proj>/notes/NN.md`（NN 与 `svg_output/NN.svg` 的词干对齐，两位数字），使技能脚本按页发现备注。全空/纯空白的备注条目不写文件；若所有条目都为空，则从传给适配器的元组中整体剔除，不触发 `--with-notes`。备注仅支持 `render-svgs` 路径（需要页数对齐），`render-project` 不接受 `motion`。

成功路径通过 `motion_applied` 回传实际生效的参数与写入条数（`notes_count`）；未启用动效时为空对象。

对象动画（`animate_elements`）默认关闭。M5 spike 实测：quick-generate 扁平导出下 `-a auto` 会对**顶层 `<g id>` 分组**生成原生进场动画；没有分组 id 的页面不会产生动画，但也不会报错。

> **Win7 分支专属说明**：`motion` 的所有字段（转场/时长/自动换片/对象动画/备注）最终都映射为技能脚本的 argv；技能脚本需要 Python ≥ 3.9 解释器。因此在 win7 上使用动效功能前，必须先通过 `SAGE_PPT_MASTER_PYTHON` 指向一个 3.9+ 的解释器（与使用模板的要求相同）。备注正文由服务层用 pathlib 写入 `<proj>/notes/NN.md`，该步骤本身在 3.8 后端也能运行；但 `--with-notes` 标志的执行发生在技能脚本中，因此同样要求 3.9+。 旁白同理：`notes_to_audio.py` 需要 3.9+ 解释器，`edge-tts>=7.3.1` 已加入 `requirements-py38.txt`（py38 兼容）。

## 音频旁白（P3.2）

P3.2 在 `render-svgs` 请求上增加可选 `narration` 对象：把每页的演讲者备注经 **edge-tts**（微软 Edge 在线语音）合成为 mp3，再嵌入 PPTX 并按每页音频时长自动换片。**缺省（`narration` 为 null）时行为与 P3.1 完全一致**，不合成音频、不加任何旁白参数。

| 字段 | 类型 | 语义 | 约束 |
|------|------|------|------|
| `provider` | string | 合成引擎 | 目前仅 `edge`，其他值 400 |
| `voice` | string | 语音 | 默认 `zh-CN-XiaoxiaoNeural`；前端提供晓晓 / 云希 / 云健 / 晓伊 4 个中文语音，接口不限制取值 |
| `rate` | string | 语速（edge-tts 格式） | 默认 `+0%`；前端提供 −20% / −10% / +0% / +10% / +20% 5 档 |
| `auto_advance_by_audio` | bool | 按音频时长自动换片 | 默认 `true`；前端固定 `true` |

前置校验（`PresentationInputError` → 端点统一转 400）：

- 页数不得超过 `MAX_NARRATION_SLIDES = 30`（在线合成逐页耗时，硬限避免大文档长时间阻塞）；
- **必须同时携带 `motion.notes`，且每页备注非空**——备注既是演讲者备注，也是旁白文本来源。启用旁白却缺备注或存在空白页时直接拒绝，错误信息给出「非空 / 总数」两个数字。

处理顺序（质量门禁通过之后）：

```
-> 备注写入 <proj>/notes/NN.md（与 P3.1 相同）
-> synthesize_narration() 调用 notes_to_audio.py <proj> --voice <v> --rate <r>
      产出 <proj>/audio/manifest.json + audio/*.mp3
-> 校验 audio/*.mp3 文件数 == svg_output/*.svg 页数（不一致视为失败）
-> svg_to_pptx.py 追加 --narration-audio-dir <audio> 与 --use-narration-timings
```

说明：

- 旁白走 **edge-tts 在线合成，需要联网**；离线环境请勿启用。
- 页数校验以 `audio/*.mp3` 实际文件数为准，**不依赖 manifest 内的 slides 数组**——`notes_to_audio.py` 只把元数据（schema / provider / voice_ref / 音频格式）写入 manifest，不写逐页数组（M5 真机踩坑）。
- `narration_applied` 回执包含 `voice` / `rate` / `slide_count` / `audio_dir`；`audio_dir` 指向临时合成目录，请求结束后随临时项目一并清理，仅供排障参考。
- 旁白仅支持 `render-svgs` 路径（需要逐页备注对齐页数），`render-project` 不接受旁白。
## 质量门禁语义

质量报告由 `svg_quality_checker.py` 产出，适配器把它归一为三层结果：

- **是否通过**：以 `categories.blocking.count == 0` 为准；该字段缺失时回退 `summary.errors`；
- **阻塞问题**：`categories.blocking.issues[]`，存在则**不转换**；
- **非阻塞警告**：`categories.introduced.issues[]` + `categories.inherited.issues[]`，不影响通过。

质量门禁不通过是**正常业务结果**，不是 HTTP 错误：端点返回 HTTP 200、`success=false`、`quality_passed=false`、携带 `blocking_errors`，且**不产生输出文件**。前端据 `quality_passed` 区分「质量门禁未通过」与「转换阶段失败」（后者 `quality_passed=true` 但 `success=false`）。

## API 契约

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/api/v1/presentation/environment` | 技能完整性自检（`attribution_guard` + 解释器版本） |
| GET | `/api/v1/presentation/templates` | 模板库列表（可选 `?kind=` 过滤） |
| POST | `/api/v1/presentation/templates/refresh` | 重扫模板库 |
| POST | `/api/v1/presentation/render-svgs` | 一组 SVG 字符串 → PPTX |
| POST | `/api/v1/presentation/render-project` | 已有 ppt-master 项目目录 → PPTX |

`RenderSvgRequest`：`workspace_path`、`filename`、`svg_slides[]`（均为必填，字符串非空）；可选 `template_ids[]`（`kind:id` 形式，每类最多一个）；可选 `motion`（字段语义见 P3.1 节）；可选 `narration`（字段语义见 P3.2 节）。`motion` 与 `narration` 缺省即传统行为。

`RenderResponse`：

```json
{
  "success": true,
  "output_path": "/abs/path/presentation.pptx",
  "quality_passed": true,
  "blocking_errors": [],
  "warnings": [],
  "summary": {"total": 3, "passed": 3, "warnings": 0, "errors": 0},
  "message": "生成成功",
  "templates_applied": ["brand:anthropic"],
  "motion_applied": {
    "transition": "fade",
    "transition_duration": 0.8,
    "auto_advance": 5.0,
    "animate_elements": true,
    "notes_count": 2
  },
  "narration_applied": {
    "voice": "zh-CN-XiaoxiaoNeural",
    "rate": "+0%",
    "slide_count": 3,
    "audio_dir": "/tmp/ppt-master-xxxx/proj/audio"
  }
}
```

`motion_applied` 在未启用动效时为空对象；`notes_count` 是实际写盘的备注页数（空白条目不计）。`narration_applied` 在未启用旁白时为空对象；`audio_dir` 为临时合成目录，请求结束后清理。

`EnvironmentResponse`：`{ready, skill_root?, python?, error?, narration_ready?}`。`narration_ready` 标记当前后端能否 `import edge_tts`（旁白能否启用），**不影响 `ready` 本身**——未装 edge-tts 时仍可正常做无旁白的渲染。
`TemplateListResponse`：

```json
{
  "available": true,
  "error": null,
  "templates": [
    {"kind": "layout", "template_id": "editorial_bleed", "name": "editorial_bleed",
     "summary": "…", "primary_color": null, "canvas_format": "ppt169",
     "page_count": 10, "page_types": ["hero_full", "…"], "root_path": "/abs/…"}
  ]
}
```

`TemplateRefreshResponse`：`{"available": true, "count": 44}`（真实技能库实测 44 个：品牌 21 / 风格 14 / 版式 7 / 整套 2）。

状态码约定：

| 场景 | 状态码 |
|------|--------|
| 正常渲染（含质量门禁不通过） | 200 |
| 入参非法（页数/大小/文件名越界、workspace 不合法、模板 ID 未知或同类重复、动效参数越界或备注条数不符、旁白 provider 非 edge 或启用旁白却缺备注/超 30 页） | 400 |
| `svg_slides` 为空列表 | 422（pydantic v1 的 `min_length` 不校验 `list`，端点显式拒绝） |
| 环境不可用时渲染 | 200 + `success=false`（`environment` 端点以 `ready=false` 提前暴露） |

端点为同步 `def`，由 FastAPI 放入线程池执行，避免阻塞事件循环（子进程调用是阻塞的）。

## Python 3.8 适配（win7 分支专属）

`release/win7` 的后端运行在 Python 3.8 / pydantic 1.x 上，与 main（3.10 / 2.x）有两处必要差异：

1. **解释器版本守卫**：ppt-master 技能脚本内部使用 PEP 604（`str | int`）等 3.9+ 语法，3.8 解释器会直接 `TypeError`。适配器 `check_environment()` 在完整性校验通过后探测目标解释器版本，低于 3.9 则抛 `PptMasterEnvError`，提示“ppt-master 技能脚本需要 Python >= 3.9 …请设置 `SAGE_PPT_MASTER_PYTHON` 指向兼容版本的解释器”。因此在 win7 上用默认的 py38 后端打开对话框，环境自检会**如实**返回 `ready=false`，需配置 `SAGE_PPT_MASTER_PYTHON` 指向 ≥ 3.9 的解释器才能生成。
2. **空列表 422**：pydantic v1 不对 `List[str]` 执行 `min_length`，`render_svgs_endpoint` 显式检查 `svg_slides` 为空时返回 422，与 v2 行为对齐。

这两处都是 win7 兼容修复，按双分支策略不回灌 main。

## 安全与边界约束

- **无 shell**：子进程以参数列表传入，杜绝命令注入；工作目录固定为技能根；
- **超时**：单次调用默认 180 秒，超时抛 `PptMasterRunError`；
- **编码**：stdout/stderr 统一 UTF-8 解码、`errors="replace"`，避免 Windows 控制台编码崩溃；
- **路径围栏**：`workspace_path` 经 `validate_workspace` 校验，产物路径经 `resolve_within` 约束在 workspace 内；`filename` 只允许文件名、必须以 `.pptx` 结尾；
- **资源上限**：单次最多 200 页、单页 SVG ≤ 5 MB、空页直接拒绝。

## 环境配置与排障

| 变量 | 作用 | 默认 |
|------|------|------|
| `SAGE_PPT_MASTER_ROOT` | 技能目录或其仓库根 | 先试 `~/project/ppt-master/skills/ppt-master`，再试 `/opt/agent-skills/ppt-master` |
| `SAGE_PPT_MASTER_PYTHON` | 调用技能脚本的解释器（**win7 上必须 ≥ 3.9**） | 后端进程的 `sys.executable` |

依赖：`python-pptx==0.6.23`（转换核心；0.7.0+ 已弃 Python 3.8，故钉此版本）。`XlsxWriter` / `skia-pathops` / `uharfbuzz` 为可选增强；`PyMuPDF` 仅在 pdf_to_md 工具校验流程中使用（AGPL），因此**不捆绑**技能，只做原位调用。P3.2 旁白额外依赖 `edge-tts>=7.3.1`（纯 Python asyncio，py38 兼容，已加入 `requirements-py38.txt`）。
常见错误对照：

| 现象 | 原因 | 处理 |
|------|------|------|
| `environment` 返回 `ready=false`，提示“未找到 ppt-master 技能目录” | 技能目录缺失或路径未设 | 设置 `SAGE_PPT_MASTER_ROOT` |
| `ready=false`，提示“完整性校验失败” | 技能目录被改动/不完整 | 恢复完整官方技能目录（守卫按相对路径校验） |
| `ready=false`，提示“需要 Python >= 3.9” | 目标解释器是 3.8 | 用 `SAGE_PPT_MASTER_PYTHON` 指向 ≥ 3.9 解释器 |
| `ready=false`，提示无法运行/无法解析解释器 | `SAGE_PPT_MASTER_PYTHON` 路径错误或不可执行 | 修正解释器路径 |
| 运行时报 `ModuleNotFoundError: pptx` | 解释器环境缺 `python-pptx` | 在该解释器环境安装依赖或改用后端环境 |
| `environment` 返回 `narration_ready=false`，前端旁白开关置灰 | 后端环境未安装 `edge-tts` | 在 `sage-backend` 环境 `pip install edge-tts>=7.3.1` |
| 旁白合成失败，报音频页数与 SVG 页数不一致 | 某页备注为空，`notes_to_audio.py` 跳过该页未产出 mp3 | 启用旁白前确保每页都有非空备注 |
| 旁白合成超时 / 网络错误 | edge-tts 需联网，离线或被墙 | 联网后重试；离线环境不启用旁白 |

## 前端

Office 页新增「SVG → 可编辑 PPT」区块，点「打开」弹出 `PresentationDialog`（`size="xl"`）：

- **每次打开重新自检环境**——技能目录/解释器可能被移动或卸载，同时清空上一轮产物与错误；
- **导入方式**：多选 `.svg` 文件（按添加顺序即页序），或在「或粘贴 SVG 源码」中粘贴含 `<svg>` 的文本；
- **模板库（可选）**：打开对话框时并行拉取模板列表，按四类分组渲染下拉，每类最多选一个（默认「不使用」）；右上角「刷新模板库」重扫技能目录并重新加载；选中版式/整套且所有 SVG 均无 `data-pptx-layout` 时显示内联提示；
- **动效与备注（可选，P3.1）**：折叠面板内设置转场（默认「不使用」）、转场时长、自动换片秒数、对象动画开关；备注按页填写，条数与页数对齐（增删页时同步）；只有改动过配置才提交 `motion`，未改动时请求体与传统行为一致；
- **音频旁白（可选，P3.2）**：折叠面板内的开关「为每页备注生成音频旁白」，仅在 `environment.narration_ready === true` 时可勾选，否则置灰并提示「edge-tts 未安装或后端环境异常」；勾选后可选语音（晓晓 / 云希 / 云健 / 晓伊）与语速（5 档），提交时携带 `narration`（`provider: edge`、`auto_advance_by_audio: true`）。未勾选或所有备注为空时不提交 `narration`；
- **页序管理**：每页可上移/下移/移除，显示文件名与大小；
- **文件名**：默认 `presentation.pptx`，未以 `.pptx` 结尾时自动补全；
- **提交**：需绑定工作区、至少一页、环境 `ready` 才可点击「生成 PPTX」；选中模板时以 `template_ids`（`kind:id`）提交；
- **任务中心**：渲染期间注册 `presentation:render` 任务，成功/失败如实回写；
- **质量报告**：`QualityReport` 显示状态标签（生成成功 / 生成未完成 / 质量门禁未通过）、页数统计、阻塞问题与警告（各最多显示 50 条），成功时给出产物路径；应用了模板时另显示「已应用模板」。

若未绑定工作区，对话框提示“请先绑定工作区后再生成演示文稿”。

## 测试

- 后端 107 个：适配器 30（其中 1 个验证低版本解释器拒绝分支，Python ≥ 3.9 环境下跳过；含旁白 4）、服务 32（含旁白 5：语音/语速透传、audio_dir 传给 convert、缺备注报错、超 30 页报错、回执字段）、路由 28（含旁白 4：`environment` 回传 `narration_ready`、`narration` 透传、缺备注 400、provider 非 edge 400）、模板注册表 16、真实冒烟 1。真实冒烟需要真实技能目录（`SAGE_PPT_MASTER_ROOT`），不具备时自动 SKIP；
- 前端 18 个：对话框导入/校验/提交/质量报告渲染 + 模板选择器（空库隐藏、分组渲染、选中提交、结构化提示、刷新重载）+ 动效面板（转场/时长/自动换片/对象动画/备注映射、未改动时不提交 `motion`）。旁白面板（P3.2）暂无独立前端单测，后端契约由上述 13 个旁白后端测试覆盖。
## 已知限制与路线图

**Phase 1（已完成）**

- SVG 由对话/智能体或手工产出，本集成不做 AI 创作；
- 只走 `--quick-generate` 快速导出路径（模板系统由 Phase 2 接入）；
- 不支持 PDF/图片直接转 PPT；
- win7 后端为 Python 3.8，默认不能直接运行技能脚本，需另配 ≥ 3.9 解释器（同样适用于模板安装步骤）。

**Phase 2（已完成）**

- 模板系统：SQLite 存储模板（v23）、管理 API（列表/刷新）、对话框内四类模板选择器、转换前安装与 `templates_applied` 回传。

**Phase 3（进行中）**

- P3.1（已完成，2026-11-29）：转场（8 种白名单）、转场时长、自动换片、对象动画（`-a auto`，默认关闭）、演讲者备注（`notes/NN.md` → `--with-notes`），`motion_applied` 回执；
- P3.2（已完成，2026-11-29）：音频旁白——edge-tts 在线合成每页备注为 mp3，按音频时长自动换片；要求每页备注非空、页数 ≤ 30，`narration_applied` 回执，`environment.narration_ready` 探测；
- 待办：编辑美化、图片转 PPT 等后续子项。
