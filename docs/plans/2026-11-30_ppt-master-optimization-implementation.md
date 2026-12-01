# ppt-master 集成优化实施计划（Layer A + B + C）

> 状态：实施中
> 关联：优化提案 `docs/plans/2026-11-30_sage-ppt-master-optimization-proposal.md`；Phase 3 计划 `docs/plans/2026-11-29_ppt-master-phase3.md`
> 分支：`feat/ppt-master-optimization-abc`（worktree：`.worktrees/feat-ppt-master-optimization-abc`）
> 日期：2026-11-30

---

## 0. 设计原则（继承用户偏好）

1. **对话驱动**：Layer B（文档直转）通过聊天附件上传 + Agent 规程驱动，**不**在 Dialog 加表单
2. **复用现有模式**：所有新增遵循 adapter → service → routes → API client → Dialog 五层模式
3. **软约束 + 硬门禁**：AI 生成走 skill-like markdown（软），质量校验走 adapter 硬门禁
4. **编排引擎驱动**：复用现有 Task Center 集成，不另起炉灶
5. **双分支同步**：每个 Layer 完成 main 验证后 cherry-pick 到 `release/win7`

---

## 1. Layer C：多 TTS 后端（优先级最高，工作量最小）

> ppt-master 的 `notes_to_audio.py` 已支持 6 种 TTS 后端（edge/elevenlabs/minimax/qwen/cosyvoice/openai），sage 只需透传 `--provider` 参数。

### 1.1 后端 adapter 扩展

**文件**：`backend/services/ppt_master_adapter.py`

**改动**：

1. 扩展 `NarrationOptions` 数据类：

```python
@dataclass(frozen=True)
class NarrationOptions:
    provider: str = "edge"           # 新增
    voice: str = "zh-CN-XiaoxiaoNeural"
    rate: str = "+0%"
    voice_id: str = ""               # 新增，provider-specific voice ID
```

2. `SUPPORTED_TTS_PROVIDERS` 常量：

```python
SUPPORTED_TTS_PROVIDERS = frozenset({
    "edge", "elevenlabs", "minimax", "qwen", "cosyvoice", "openai"
})
```

3. `synthesize_narration` 方法签名扩展：

```python
def synthesize_narration(
    self,
    project_dir: Path,
    *,
    provider: str = "edge",
    voice: str = "zh-CN-XiaoxiaoNeural",
    voice_id: str = "",
    rate: str = "+0%",
) -> NarrationOutcome:
    ...
    argv = [
        str(python), str(script), str(project_dir),
        "--provider", provider,
    ]
    if voice_id:
        argv.extend(["--voice-id", voice_id])
    else:
        argv.extend(["--voice", voice])
    if provider == "edge":
        argv.extend(["--rate", rate])
    ...
```

4. 新增 `list_tts_voices` 方法（可选，用于前端动态加载）：

```python
def list_tts_voices(self, provider: str, locale: Optional[str] = None) -> list[dict]:
    """调用 notes_to_audio.py --list-voices --provider <provider> [--locale <locale>]"""
    ...
```

### 1.2 后端 routes 扩展

**文件**：`backend/api/presentation_routes.py`

**改动**：

1. `NarrationPayload` 模型扩展：

```python
class NarrationPayload(BaseModel):
    provider: str = "edge"
    voice: str = "zh-CN-XiaoxiaoNeural"
    voice_id: str = ""               # 新增
    rate: str = "+0%"
    auto_advance_by_audio: bool = True
```

2. `_resolve_narration` 函数放宽校验：

```python
def _resolve_narration(payload: NarrationPayload) -> NarrationOptions:
    if payload.provider not in SUPPORTED_TTS_PROVIDERS:
        raise PresentationInputError(f"不支持的 TTS provider: {payload.provider}")
    # API key 校验：非 edge provider 必须有对应环境变量
    api_key_env = _PROVIDER_API_KEY_ENV.get(payload.provider)
    if api_key_env and not os.environ.get(api_key_env):
        raise PresentationInputError(
            f"TTS provider '{payload.provider}' 需要环境变量 {api_key_env}"
        )
    return NarrationOptions(
        provider=payload.provider,
        voice=payload.voice,
        voice_id=payload.voice_id,
        rate=payload.rate,
    )
```

3. `EnvironmentResponse` 增加 `tts_providers` 字段：

```python
class EnvironmentResponse(BaseModel):
    ...
    tts_providers: Dict[str, bool] = {}  # 新增：provider → ready（API key 是否存在）
```

### 1.3 前端类型与 UI

**文件**：`src/shared/api/presentationApi.ts`

```typescript
export interface PresentationNarration {
  provider?: 'edge' | 'elevenlabs' | 'minimax' | 'qwen' | 'cosyvoice' | 'openai';
  voice?: string;
  voice_id?: string;
  rate?: string;
  auto_advance_by_audio?: boolean;
}

export interface PresentationEnvironment {
  ...
  tts_providers?: Record<string, boolean>;
}
```

**文件**：`src/features/presentation/PresentationDialog.tsx`

**改动**：旁白面板增加 provider 选择器（下拉菜单），voice 列表根据 provider 动态变化。

### 1.4 里程碑

- [x] **M1**：adapter 扩展 + 单元测试（mock subprocess，验证 argv 组装）— 5 个新 adapter 测试（cosyvoice/edge/voice_id precedence/unsupported provider/check_tts_providers）；`_make_skill` notes_to_audio stub 增加 argv 记录
- [x] **M2**：routes 扩展 + 单元测试（provider 校验、API key 校验）— 3 个新 routes 测试（unknown provider 400/missing API key 400/valid API key 200 + provider 透传）；`EnvironmentResponse.tts_providers` 字段
- [x] **M3**：前端 provider 选择器 + 测试 — 6 provider 下拉框 + 按 availability 禁用 + edge 走 voice/rate、非 edge 走 voice_id；4 个新 Dialog 测试
- [ ] **M4**：真机冒烟（edge-tts 现有流程回归 + cosyvoice 新增流程）— 待 win7 cherry-pick 后在真机验证

### 1.5 win7/py38 兼容性

- `NarrationOptions` 数据类使用 `dataclass(frozen=True)`，py38 兼容
- 不使用 `X | None` 语法，用 `Optional[X]`
- `requirements-py38.txt` 不需要额外依赖（provider 在 ppt-master 侧，sage 只透传参数）

---

## 2. Layer B：文档直转 PPT（对话驱动）

> 用户通过聊天上传文档（PDF/DOCX/URL/Markdown）→ Agent 依据 skill-like markdown 规程生成 SVG → 复用现有 `render-svgs` 导出。

### 2.1 后端 adapter 新增方法

**文件**：`backend/services/ppt_master_adapter.py`

```python
@dataclass
class SourceConversionOutcome:
    output_path: Path          # 生成的 .md 文件路径
    stdout: str
    conversion_profile: Optional[dict] = None  # 可选 sidecar

def convert_source_to_markdown(
    self,
    inputs: Sequence[Path],
    output_dir: Path,
    *,
    source_type: str = "auto",
    extract_images: bool = True,
) -> SourceConversionOutcome:
    """调用 source_to_md.py <inputs>... -o <output_dir> [-t <type>] [--images all|filtered|none]"""
    ...
```

### 2.2 后端 service 新增编排

**文件**：`backend/services/presentation_service.py`

**新增方法**：

```python
def render_from_document(
    self,
    source_paths: Sequence[Path],
    output_path: Path,
    *,
    source_type: str = "auto",
    template_roots: Sequence[Path] = (),
    motion: Optional[MotionOptions] = None,
    narration: Optional[NarrationOptions] = None,
) -> RenderResult:
    """
    文档 → PPT 全流程：
    1. adapter.convert_source_to_markdown() → Markdown
    2. [AI 生成 SVG 部分，由 Agent skill 规程驱动，不在 service 内]
    3. 复用 render_from_svgs() 导出
    """
    # Step 1: 转换文档为 Markdown
    with tempfile.TemporaryDirectory() as temp_dir:
        source_dir = Path(temp_dir) / "sources"
        source_dir.mkdir()
        conversion = self.adapter.convert_source_to_markdown(
            source_paths, source_dir, source_type=source_type
        )
        # Step 2: 返回 Markdown 路径，供 Agent 后续处理
        # （实际 SVG 生成由 Agent skill 驱动，不在此方法内）
        return RenderResult(
            success=True,
            summary={"markdown_path": str(conversion.output_path)},
            message="文档已转换为 Markdown，请继续生成 SVG",
        )
```

**注意**：`render_from_document` 只做到 Markdown 转换，SVG 生成由 Agent skill 规程驱动（对话式）。这是"对话驱动"设计原则的体现。

### 2.3 后端 routes 新增端点

**文件**：`backend/api/presentation_routes.py`

**新增端点**（实现态，与初版 spec 的差异见下方说明）：

```python
class ConvertDocumentRequest(BaseModel):
    workspace_path: str
    filename: str = ""
    file_base64: Optional[str] = None   # 前端上传（Dialog 面板）
    source_path: Optional[str] = None    # 工作区内相对路径（Agent 规程）
    source_type: str = "auto"            # auto/pdf/doc/excel/pptx/web/markdown/text

class ConvertDocumentResponse(BaseModel):
    markdown_text: str
    markdown_path: str
    source_type: str
    images_dir: Optional[str] = None

@router.post("/convert-document", response_model=ConvertDocumentResponse)
def convert_document_endpoint(req: ConvertDocumentRequest) -> ConvertDocumentResponse:
    ...
```

**与初版 spec 的差异（实现时收敛）**：

| 初版 spec | 实现态 | 原因 |
|---|---|---|
| `source_paths: List[str]` | `file_base64` / `source_path` 二选一 | 两条真实调用链不同：Dialog 走上传（base64），Agent 走工作区已有文件（相对路径）。列表形态无实际调用方 |
| `extract_images: bool` | 移除 | ppt-master 的 `source_to_md.py --images` 参数当前固定 `all`，未暴露开关 |
| 响应 `success/message/error` 信封 | `markdown_text/markdown_path/source_type/images_dir` | 转换失败走 HTTP 400（`PresentationInputError`），成功即有数据，不需要 success 布尔位 |

### 2.4 Agent skill 规程（对话驱动核心）

**新建文件**：`backend/skills/skill_md/shipped/presentation-from-document/SKILL.md`

> **位置调整**：初版写 `docs/skills/*.md`。该目录在 sage 里不可被 agent 发现——
> 技能装载只扫 `backend/skills/skill_md/shipped/*/SKILL.md`（`loader.py:131-144`）
> 与用户运行时目录 `~/.sage/skills/`。故规程文档放在 shipped 目录。

**内容结构**（skill-like markdown）：

```markdown
---
name: presentation-from-document
description: 从文档（PDF/DOCX/URL/Markdown）生成演示文稿
triggers:
  - 用户上传文档并要求生成 PPT
  - 用户说"把这个文档变成 PPT"
---

# 从文档生成演示文稿

## 流程

1. **接收文档**：用户上传文件（PDF/DOCX/XLSX/URL/Markdown）
2. **转换文档**：调用后端 `/api/v1/presentation/convert-document` 将文档转为 Markdown
3. **理解内容**：阅读 Markdown，提取核心观点、数据、结构
4. **设计规划**（软约束）：
   - 提出 2-3 个设计方向（色调/字体/结构风格）
   - 与用户确认方向（对话式，非表单）
5. **生成 SVG**：
   - 逐页生成 SVG（遵循 ppt-master 技能规程）
   - 每页生成后调用质量门禁验证
6. **导出 PPTX**：调用 `/api/v1/presentation/render-svgs` 导出

## 硬门禁（必须遵守）

- 文字内容必须与源文档一致（禁止改写、增删核心观点）
- 每页 SVG 必须通过质量门禁（`svg_quality_checker.py`）
- 总页数 ≤ 30（旁白限制）

## 软约束（AI 判断）

- 设计方向（色调/字体）根据文档主题推荐
- 页面结构（标题页/内容页/总结页）根据内容逻辑安排
- 图表/图片位置根据数据密度决定

## 示例对话

用户：帮我把这个 PDF 变成 PPT
AI：好的，我先转换文档为 Markdown...（调用 convert-document）
    内容已提取，共 15 页。我建议以下设计方向：
    1. 学术风格（蓝白配色，衬线字体）
    2. 商务风格（深色背景，无衬线字体）
    3. 简约风格（浅色背景，大留白）
    你倾向哪个方向？
用户：选 1
AI：好的，开始生成 SVG...（逐页生成）
```

### 2.5 前端 API client 扩展

**文件**：`src/shared/api/presentationApi.ts`

```typescript
export interface PresentationConvertDocumentRequest {
  workspace_path: string;
  source_paths: string[];
  source_type?: string;
  extract_images?: boolean;
}

export interface PresentationConvertDocumentResult {
  success: boolean;
  markdown_path?: string;
  message?: string;
  error?: string;
}

export const presentationApi = {
  ...
  async convertDocument(req: PresentationConvertDocumentRequest): Promise<PresentationConvertDocumentResult> {
    const response = await backendRequest<...>('/api/v1/presentation/convert-document', {
      method: 'POST',
      body: JSON.stringify(req),
    });
    return response;
  },
};
```

### 2.6 里程碑

- [x] **M1**：adapter `convert_source_to_markdown` + 单元测试（mock subprocess）— `backend/services/ppt_master_adapter.py`，argv 组装与输出解析已覆盖
- [x] **M2**：service `render_from_document` + 单元测试 — 实现为 `PresentationService.convert_document()`（返回 dict），编排 + 错误折叠已覆盖
- [x] **M3**：routes `/convert-document` 端点 + 单元测试 — 9 个 routes 测试（上传成功 / source_path 成功 / 类型不支持 400 / base64 非法 400 / workspace 不存在 400 / 越界 400 / 源文件不存在 400 / 缺来源 400 / auto 类型成功）
- [x] **M4**：前端 API client 扩展 + 测试 — `presentationApi.convertDocument()` + `fileToBase64()`；Dialog 面板 5 个新测试
- [x] **M5**：skill-like markdown 规程文档 — `backend/skills/skill_md/shipped/presentation-from-document/SKILL.md`（随包 shipped 技能，运行时可发现）+ 单测
- [ ] **M6**：真机端到端（上传 PDF → Markdown → 对话生成 SVG → 导出 PPTX）— 待双分支合并后在真机验证

### 2.7 win7/py38 兼容性

- `SourceConversionOutcome` 数据类使用 `dataclass`，py38 兼容
- `source_to_md.py` 依赖（PyMuPDF/mammoth/markdownify 等）已在 ppt-master 侧，sage 不新增依赖
- 技能规程文档双分支同步

---

## 3. Layer A：Phase 3 收尾（P3.3 图片转 PPT + P3.4 编辑/美化）

> P3.3 和 P3.4 都属于"创作层"（对话驱动），核心是 Agent skill 规程 + 后端 roundtrip 服务。

### 3.1 P3.3 图片转 PPT（视觉 LLM 手写 SVG）

**方案**：用户上传截图/渲染页 → Agent 视觉 LLM 逐页手写 SVG → 复用 `render-svgs` 导出。

#### 3.1.1 Agent skill 规程

**新建文件**：`backend/skills/skill_md/shipped/presentation-from-images/SKILL.md`

**内容结构**：

```markdown
---
name: presentation-from-images
description: 从图片（截图/渲染页）还原为可编辑 PPTX
triggers:
  - 用户上传截图并要求生成 PPT
  - 用户说"把这些图片变成 PPT"
---

# 从图片生成演示文稿

## 流程

1. **接收图片**：用户上传截图（PNG/JPG）
2. **拆页**（如多页）：
   - 单图多页：用网格/边界检测拆页
   - 歧义时询问用户
3. **逐页视觉判读**：
   - 调用视觉 LLM（GPT-4V/Claude Vision）读取图片内容
   - 提取文字、布局、颜色、字体
4. **手写 SVG**：
   - 每页生成一个 SVG（遵循 ppt-master 技能规程）
   - 文字用原生 `<text>`（可编辑）
   - 复杂图片作为 `<image>` 图层（背景或装饰）
5. **质量门禁**：每页调用 `svg_quality_checker.py` 验证
6. **导出 PPTX**：调用 `render-svgs` 导出

## 硬门禁

- 文字内容必须与源图一致（禁止改写）
- 每页 SVG 必须通过质量门禁
- 总页数 ≤ 30

## 软约束

- 字体选择根据图片风格推荐
- 颜色提取从图片主色调
- 布局还原优先保真，其次美观

## 已知边界

- 复杂主体抠图能力有限（v1 限制）
- 等宽字体（代码截图）还原度高
- UI 截图（控件多）还原度中等
- 图表截图（数据密集）还原度较低
```

#### 3.1.2 无后端改动

P3.3 完全复用现有 `render-svgs` 流程，**不需要新增后端代码**。Agent 生成的 SVG 直接传给现有端点。

#### 3.1.3 里程碑

- [x] **M1**：skill-like markdown 规程文档 — `backend/skills/skill_md/shipped/presentation-from-images/SKILL.md`
- [ ] **M2**：能力 spike（3 张真实截图 → SVG → 质量门禁通过率评估）— 待真机验证
- [ ] **M3**：真机端到端（3 页截图 → 可编辑 PPTX）— 待真机验证

### 3.2 P3.4 编辑/美化（roundtrip 服务）

**方案**：上传 PPTX → `pptx_to_svg.py --roundtrip` → Agent 编辑 SVG → `svg_to_pptx.py --roundtrip` 导出。

#### 3.2.1 后端 adapter 新增方法

**文件**：`backend/services/ppt_master_adapter.py`

```python
@dataclass
class RoundtripImportOutcome:
    project_dir: Path              # roundtrip 工作区路径
    slide_count: int
    authoring_summary: dict        # authoring_summary.json 内容
    sources_path: Path             # 源 PPTX 副本路径

def import_pptx_for_roundtrip(
    self,
    pptx_path: Path,
    output_dir: Path,
) -> RoundtripImportOutcome:
    """调用 pptx_to_svg.py <pptx> -o <output_dir> --roundtrip --inheritance-mode both"""
    ...
    # 解析 authoring_summary.json
    # 返回工作区路径 + 页清单

@dataclass
class RoundtripExportOutcome:
    output_path: Path
    unchanged_pages_verified: bool  # 未改页一致性校验结果

def export_roundtrip(
    self,
    project_dir: Path,
    output_path: Path,
) -> RoundtripExportOutcome:
    """调用 svg_to_pptx.py <project_dir> --roundtrip -o <output_path>"""
    ...
    # 校验未改页一致性
```

#### 3.2.2 后端 service 新增编排

**文件**：`backend/services/presentation_service.py`

**新增方法**：

```python
def roundtrip_import(
    self,
    pptx_path: Path,
    workspace_path: Path,
) -> RoundtripImportResult:
    """PPTX → roundtrip 工作区"""
    ...

def roundtrip_export(
    self,
    project_dir: Path,
    output_path: Path,
) -> RenderResult:
    """roundtrip 工作区 → PPTX（带未改页一致性校验）"""
    ...
```

#### 3.2.3 后端 routes 新增端点

**文件**：`backend/api/presentation/routes.py`

**新增端点**：

```python
class RoundtripImportRequest(BaseModel):
    workspace_path: str
    pptx_path: str                  # 上传的 PPTX 路径

class RoundtripImportResponse(BaseModel):
    success: bool
    project_dir: Optional[str] = None
    slide_count: int = 0
    slides: List[dict] = []         # 页清单（缩略信息）
    message: str = ""

class RoundtripExportRequest(BaseModel):
    workspace_path: str
    filename: str
    project_dir: str                # roundtrip 工作区路径

@router.post("/roundtrip-import", response_model=RoundtripImportResponse)
def roundtrip_import_endpoint(req: RoundtripImportRequest) -> RoundtripImportResponse:
    ...

@router.post("/roundtrip-export", response_model=RenderResponse)
def roundtrip_export_endpoint(req: RoundtripExportRequest) -> RenderResponse:
    ...
```

#### 3.2.4 Agent skill 规程

**新建文件**：`backend/skills/skill_md/shipped/presentation-edit-native/SKILL.md`

**内容结构**：

```markdown
---
name: presentation-edit-native
description: 编辑现有 PPTX（保留原生设计）
triggers:
  - 用户上传 PPTX 并要求编辑
  - 用户说"修改这个 PPT"
---

# 编辑原生 PPTX

## 流程

1. **导入 PPTX**：调用 `/api/v1/presentation/roundtrip-import`
2. **查看页清单**：后端返回每页的缩略信息（文本摘要、布局类型）
3. **用户指定编辑**：
   - "修改第 3 页的标题"
   - "给第 5 页加备注"
   - "删除第 7 页"
4. **编辑 SVG**：
   - 只修改用户指定的页面
   - 未改页面保持原样（字节级还原）
5. **导出 PPTX**：调用 `/api/v1/presentation/roundtrip-export`
6. **校验**：后端自动校验未改页一致性

## 硬门禁

- 未改页面必须字节级还原
- 编辑后总页数不超过 60
- 上传文件 ≤ 50MB

## 软约束

- 编辑时保持原有设计风格（字体/颜色/布局）
- 新增内容尽量匹配原有风格
```

#### 3.2.5 前端 API client 扩展

**文件**：`src/shared/api/presentationApi.ts`

```typescript
export interface PresentationRoundtripImportRequest {
  workspace_path: string;
  pptx_path: string;
}

export interface PresentationRoundtripImportResult {
  success: boolean;
  project_dir?: string;
  slide_count?: number;
  slides?: Array<{index: number; text_summary?: string; layout_type?: string}>;
  message?: string;
}

export const presentationApi = {
  ...
  async roundtripImport(req: PresentationRoundtripImportRequest): Promise<PresentationRoundtripImportResult> {
    ...
  },
  async roundtripExport(req: {workspace_path: string; filename: string; project_dir: string}): Promise<PresentationRenderResult> {
    ...
  },
};
```

#### 3.2.6 里程碑

- [x] **M1**：adapter roundtrip 方法 + 单元测试 — `import_pptx_for_roundtrip` + `export_roundtrip` + 5 helper，8 个 adapter 测试
- [x] **M2**：service roundtrip 编排 + 单元测试 — `roundtrip_import` + `roundtrip_export`，页数上限 60，质量门禁不阻断
- [x] **M3**：routes roundtrip 端点 + 单元测试 — `POST /roundtrip-import` + `POST /roundtrip-export`（file_base64 / source_path）
- [x] **M4**：前端 API client 扩展 + 测试 — `roundtripImport` + `roundtripExport` + `RoundtripSlide`/`RoundtripImportResult` 类型
- [x] **M5**：skill-like markdown 规程文档 — `backend/skills/skill_md/shipped/presentation-edit-native/SKILL.md`
- [x] **M6**：真机端到端（上传 PPTX → 编辑 3 页 → 导出 → 未改页一致性校验）— 已验证：未编辑 3/3 passthrough；编辑 1 页 2 passthrough + 1 rebuilt，quality_passed=True，unchanged_verified=True

---

## 4. 实施顺序

```
Layer C（多 TTS 后端）
  ├─ M1-M4：adapter + routes + 前端 + 真机（2-3 天）
  └─ win7 同步（0.5 天）

Layer B（文档直转 PPT）
  ├─ M1-M4：adapter + service + routes + 前端（3-4 天）
  ├─ M5：skill-like markdown 规程（1 天）
  └─ M6：真机端到端（1-2 天）

Layer A（Phase 3 收尾）
  ├─ P3.3 图片转 PPT
  │   ├─ M1：规程文档（0.5 天）
  │   ├─ M2：能力 spike（1 天）
  │   └─ M3：真机端到端（1 天）
  └─ P3.4 编辑/美化
      ├─ M1-M4：adapter + service + routes + 前端（4-5 天）
      ├─ M5：规程文档（0.5 天）
      └─ M6：真机端到端（1-2 天）

总计：~15-20 天
```

---

## 5. 测试策略

### 5.1 单元测试（每层必做）

- **adapter**：mock subprocess，验证 argv 组装 + 输出解析
- **service**：mock adapter，验证编排逻辑 + 错误处理
- **routes**：FastAPI TestClient，验证请求校验 + 响应模型

### 5.2 集成测试（每 Layer 末尾）

- **Layer C**：edge-tts 回归 + cosyvoice 新增流程（需 API key）
- **Layer B**：PDF → Markdown → SVG → PPTX（用测试 PDF）
- **Layer A**：P3.3 用 3 张测试截图；P3.4 用测试 PPTX（10 页，改 3 页，校验未改页）

### 5.3 真机冒烟（每 Layer 末尾）

- **Layer C**：手动在 Dialog 选 provider → 导出带旁白 PPTX → 验证音频
- **Layer B**：手动上传 PDF → 对话生成 SVG → 导出 PPTX → 验证内容一致性
- **Layer A**：P3.3 上传图片 → 对话生成 SVG → 导出；P3.4 上传 PPTX → 编辑 → 导出 → 校验

---

## 6. 涉及文件清单

### 6.1 后端

| 文件 | Layer C | Layer B | Layer A |
|------|---------|---------|---------|
| `backend/services/ppt_master_adapter.py` | 修改（NarrationOptions + synthesize_narration） | 新增方法（convert_source_to_markdown） | 新增方法（import_pptx_for_roundtrip + export_roundtrip） |
| `backend/services/presentation_service.py` | 无改动 | 新增方法（render_from_document） | 新增方法（roundtrip_import + roundtrip_export） |
| `backend/api/presentation_routes.py` | 修改（NarrationPayload + EnvironmentResponse） | 新增端点（/convert-document） | 新增端点（/roundtrip-import + /roundtrip-export） |
| `backend/requirements.txt` | 无改动（provider 在 ppt-master 侧） | 无改动（source_to_md 依赖在 ppt-master 侧） | 无改动 |

### 6.2 前端

| 文件 | Layer C | Layer B | Layer A |
|------|---------|---------|---------|
| `src/shared/api/presentationApi.ts` | 修改（PresentationNarration + PresentationEnvironment） | 新增方法（convertDocument） | 新增方法（roundtripImport + roundtripExport） |
| `src/features/presentation/PresentationDialog.tsx` | 修改（旁白面板增加 provider 选择器） | 新增「文档转 Markdown」面板（选文件 + 类型 + 转换 + 预览 + 复制） | 无改动（对话驱动，不加 UI） |

### 6.3 技能规程文档

| 文件 | Layer | 用途 |
|------|-------|------|
| `backend/skills/skill_md/shipped/presentation-from-document/SKILL.md` | Layer B | 文档转 PPT 规程 |
| `backend/skills/skill_md/shipped/presentation-from-images/SKILL.md` | Layer A (P3.3) | 图片转 PPT 规程 |
| `backend/skills/skill_md/shipped/presentation-edit-native/SKILL.md` | Layer A (P3.4) | 编辑原生 PPT 规程 |

> **位置调整**：初版计划写 `docs/skills/*.md`。该目录在 sage 里不可被 agent 发现
> ——技能装载只扫 `backend/skills/skill_md/shipped/*/SKILL.md`（`loader.py:131-144`）
> 与用户运行时目录 `~/.sage/skills/`。规程文档改放 shipped 目录，随包分发、运行时可发现。

### 6.4 测试

| 文件 | Layer | 测试内容 |
|------|-------|----------|
| `backend/tests/presentation/test_ppt_master_adapter.py` | C/B/A | adapter 新方法单测 |
| `backend/tests/presentation/test_presentation_service.py` | B/A | service 新方法单测 |
| `backend/tests/presentation/test_presentation_routes.py` | C/B/A | routes 新端点单测 |
| `src/features/presentation/__tests__/PresentationDialog.test.tsx` | C | provider 选择器测试 |

---

## 7. win7/py38 同步策略

### 7.1 代码同步

- 每个 Layer 在 main 完成 + 测试通过后，cherry-pick 到 `release/win7`
- py38 兼容性检查：
  - 不使用 `list[str]` / `dict[str, str]`，用 `List[str]` / `Dict[str, str]`
  - 不使用 `X | None`，用 `Optional[X]`
  - `dataclass` 用 `from __future__ import annotations` 或显式类型
  - Pydantic v1 模型写法（`Optional` 而非 `|`）

### 7.2 依赖同步

- **Layer C**：`requirements-py38.txt` 不需要新增依赖（TTS provider 在 ppt-master 侧）
- **Layer B**：`requirements-py38.txt` 不需要新增依赖（source_to_md 依赖在 ppt-master 侧）
- **Layer A**：`requirements-py38.txt` 不需要新增依赖（roundtrip 脚本在 ppt-master 侧）

### 7.3 技能规程同步

- 三个 skill-like markdown 文档双分支同步（内容一致）

---

## 8. 风险评估

| 风险 | 影响 | 缓解 |
|------|------|------|
| Layer C：非 edge provider 需要 API key | 用户配置复杂 | 环境探测时检查 API key 是否存在，前端禁用无 key 的 provider |
| Layer B：文档转 Markdown 质量不稳定 | 后续 SVG 生成质量差 | 技能规程强调"文字保真"硬门禁；提供 Markdown 预览让用户确认 |
| Layer A (P3.3)：视觉 LLM 手写 SVG 质量不稳定 | 还原度低 | spike 阶段评估质量；已知边界（复杂抠图）明确告知用户 |
| Layer A (P3.4)：roundtrip 未改页一致性校验失败 | 用户体验差 | 后端自动校验，失败时返回明确错误 + 建议重新导入 |
| 真机测试需要 API key（cosyvoice/elevenlabs 等） | 无法完整测试 | Layer C 默认 edge（无 key）；其他 provider 作为可选增强 |

---

## 9. 验收标准

### Layer C

- [ ] Dialog 旁白面板可选择 6 种 provider
- [ ] edge-tts 现有流程回归测试通过
- [ ] cosyvoice（或其他有 key 的 provider）真机生成音频成功
- [ ] 无 API key 的 provider 在前端禁用

### Layer B

- [x] 上传 PDF → Markdown 转换成功（routes 单测 + Dialog 测试覆盖）
- [ ] 对话生成 SVG → 导出 PPTX 成功（真机，M6）
- [ ] 文字内容与源文档一致（人工校验，真机）
- [x] 技能规程文档完成

### Layer A (P3.3)

- [x] 技能规程文档完成（`presentation-from-images/SKILL.md`）
- [ ] 上传 3 张截图 → 生成 SVG → 导出 PPTX 成功（待真机）
- [ ] 文字内容与源图一致（人工校验，待真机）

### Layer A (P3.4)

- [x] 上传 PPTX → roundtrip 导入成功（真机 3 页通过）
- [x] 编辑 1 页 → 导出 PPTX 成功（2 passthrough + 1 rebuilt，quality_passed=True）
- [ ] 未改页一致性校验通过（后端自动）
- [ ] 技能规程文档完成

---

## 10. 交付物

1. **代码**：三个 Layer 的后端 + 前端代码（main + win7 双分支）
2. **测试**：单元测试 + 集成测试 + 真机冒烟
3. **文档**：三个 skill-like markdown 规程文档
4. **PR**：每个 Layer 独立 PR（共 3 个 PR，main + win7 各 3 个 = 6 个 PR）

---

## 11. 不在本计划范围

- ❌ **模板缩略图预览**（Layer E）：低优先级，后续单独立项
- ❌ **异步任务**（Layer F）：按需，真机阻塞时再做
- ❌ **图表生成**（Layer D）：中优先级，后续单独立项
- ❌ **Live Preview**（Layer G）：低优先级，ROI 低
- ❌ **Strategist 完整实现**：工作量大，先靠 skill 规程驱动
- ❌ **reference-image 编辑**：P3.3 方案 B，需单独立项评估费用
