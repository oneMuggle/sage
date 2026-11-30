/**
 * Presentation API client — ppt-master 确定性工程层（SVG -> 原生可编辑 PPTX）。
 *
 * 后端对应 backend/api/presentation_routes.py（挂载在 /api/v1/presentation）。
 * 与 officeGenerateApi 一致使用 backendRequest（Electron 主进程带鉴权中继，
 * 网页回退模式走同源带 token 的 fetch），不在渲染层裸调 fetch。
 */

import { backendRequest } from './backendRequest';
import { handleApiError } from './utils';

/** 质量报告中的单条问题（字段来自 ppt-master，结构可能随上游演进）。 */
export interface PresentationIssue {
  code?: string;
  message?: string;
  file?: string;
  [key: string]: unknown;
}

export interface PresentationEnvironment {
  ready: boolean;
  skill_root?: string | null;
  python?: string | null;
  error?: string | null;
  /** edge-tts 是否可 import；false 或缺省时 edge 旁白控件禁用。 */
  narration_ready?: boolean | null;
  /** 各 TTS provider 是否可用（provider → ready）；缺省时只回退到 edge。 */
  tts_providers?: Record<string, boolean> | null;
}

/** 模板种类：品牌 / 风格 / 版式 / 整套。 */
export type PresentationTemplateKind = 'brand' | 'style' | 'layout' | 'deck';

export interface PresentationTemplate {
  kind: PresentationTemplateKind | string;
  template_id: string;
  name: string;
  summary: string;
  primary_color?: string | null;
  canvas_format?: string | null;
  page_count?: number | null;
  page_types: string[];
  root_path: string;
}

export interface PresentationTemplateList {
  available: boolean;
  error?: string | null;
  templates: PresentationTemplate[];
}

export interface PresentationTemplateRefreshResult {
  available: boolean;
  count: number;
  error?: string | null;
}

export interface PresentationRenderRequest {
  workspace_path: string;
  filename: string;
  svg_slides: string[];
  /** ``kind:id`` 选择；缺省或空数组表示不使用模板库。 */
  template_ids?: string[];
  /** 动效与演讲者备注；缺省表示与 Phase 1/2 完全一致的默认导出。 */
  motion?: PresentationMotion;
  /** 旁白；缺省表示不启用音频旁白。 */
  narration?: PresentationNarration;
}

/** svg_to_pptx.py 支持的转场子集（服务端白名单一致）。 */
export type PresentationTransition =
  | 'none'
  | 'fade'
  | 'push'
  | 'wipe'
  | 'split'
  | 'morph'
  | 'cut'
  | 'zoom';

export interface PresentationMotion {
  transition?: PresentationTransition;
  /** 转场时长（秒），0.1–3.0。 */
  transition_duration?: number;
  /** 每页自动换片秒数；缺省为手动换片。 */
  auto_advance?: number;
  /** 对象动画：为顶层 <g id> 分组生成原生进场动画（映射为 -a auto）。 */
  animate_elements?: boolean;
  /** 每页演讲者备注，长度须与 svg_slides 一致；空串表示该页无备注。 */
  notes?: string[];
}

/** P3.2/Layer C 旁白参数；provider 决定语音与语速的语义。 */
export type PresentationTtsProvider =
  | 'edge'
  | 'elevenlabs'
  | 'minimax'
  | 'qwen'
  | 'cosyvoice'
  | 'openai';

export interface PresentationNarration {
  /** TTS 后端；缺省 edge。 */
  provider?: PresentationTtsProvider;
  /** edge-tts 语音名，如 zh-CN-XiaoxiaoNeural。非 edge provider 忽略此字段。 */
  voice?: string;
  /** provider 专属语音 ID（如 ElevenLabs 的 voice_id）；非空时优先于 voice。 */
  voice_id?: string;
  /** 语速，如 "+0%" / "+20%" / "-10%"；仅 edge 支持。 */
  rate?: string;
  /** 按音频时长自动换片（默认 true）。 */
  auto_advance_by_audio?: boolean;
}

export interface PresentationRenderResult {
  success: boolean;
  output_path?: string | null;
  quality_passed: boolean;
  blocking_errors: PresentationIssue[];
  warnings: PresentationIssue[];
  summary: Record<string, unknown>;
  message: string;
  templates_applied: string[];
  /** 实际生效的动效参数（含 notes_count）；未启用动效时为空对象。 */
  motion_applied?: Record<string, unknown>;
  /** 实际生效的旁白参数（含 audio_dir / slide_count）；未启用旁白时为空对象。 */
  narration_applied?: Record<string, unknown>;
  /** P3.4 roundtrip 导出回执（receipt / quality_gate / verification）；非 roundtrip 路径为空对象。 */
  roundtrip?: Record<string, unknown>;
}

/** Layer B：文档 → Markdown 转换结果。 */
export interface PresentationConvertDocumentResult {
  markdown_text: string;
  markdown_path: string;
  source_type: string;
  images_dir?: string | null;
}

/** P3.4：roundtrip 页清单中的单页摘要。 */
export interface RoundtripSlide {
  index: number;
  file: string;
  /** 工作区相对路径（前端渲染用）。 */
  svg_path: string;
  text_summary: string;
  viewBox?: string | null;
  text_elements: number;
  text_characters: number;
  images: number;
  semantic_tables: number;
  semantic_shapes: number;
}

/** P3.4：roundtrip 导入结果（页清单 + 上游摘要）。 */
export interface RoundtripImportResult {
  /** roundtrip 工作区绝对路径（后端产物目录）。 */
  project_dir: string;
  slide_count: number;
  slides: RoundtripSlide[];
  authoring_summary: Record<string, unknown>;
  manifest: Record<string, unknown>;
  sources_path?: string | null;
}

function asIssueList(value: unknown): PresentationIssue[] {
  return Array.isArray(value) ? (value as PresentationIssue[]) : [];
}

function normalizeResult(raw: PresentationRenderResult): PresentationRenderResult {
  return {
    ...raw,
    blocking_errors: asIssueList(raw.blocking_errors),
    warnings: asIssueList(raw.warnings),
    summary: raw.summary ?? {},
    templates_applied: Array.isArray(raw.templates_applied) ? raw.templates_applied : [],
    motion_applied: raw.motion_applied ?? {},
    narration_applied: raw.narration_applied ?? {},
    roundtrip: raw.roundtrip ?? {},
  };
}

function normalizeTemplateList(raw: PresentationTemplateList): PresentationTemplateList {
  return {
    available: Boolean(raw.available),
    error: raw.error ?? null,
    templates: Array.isArray(raw.templates) ? raw.templates : [],
  };
}

export const presentationApi = {
  async getEnvironment(): Promise<PresentationEnvironment> {
    try {
      return await backendRequest<PresentationEnvironment>({
        path: '/api/v1/presentation/environment',
        method: 'GET',
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  async renderFromSvgs(req: PresentationRenderRequest): Promise<PresentationRenderResult> {
    try {
      const raw = await backendRequest<PresentationRenderResult>({
        path: '/api/v1/presentation/render-svgs',
        method: 'POST',
        body: req,
      });
      return normalizeResult(raw);
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 模板库列表；技能目录缺失时后端返回 available=false 而非报错。 */
  async getTemplates(kind?: PresentationTemplateKind): Promise<PresentationTemplateList> {
    try {
      const query = kind ? `?kind=${encodeURIComponent(kind)}` : '';
      const raw = await backendRequest<PresentationTemplateList>({
        path: `/api/v1/presentation/templates${query}`,
        method: 'GET',
      });
      return normalizeTemplateList(raw);
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** 重扫模板库（技能目录新增/删除模板后由用户显式触发）。 */
  async refreshTemplates(): Promise<PresentationTemplateRefreshResult> {
    try {
      return await backendRequest<PresentationTemplateRefreshResult>({
        path: '/api/v1/presentation/templates/refresh',
        method: 'POST',
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** Layer B：上传源文档（PDF/DOCX/PPTX/...）→ Markdown。 */
  async convertDocument(
    workspacePath: string,
    file: File,
    sourceType: string = 'auto',
  ): Promise<PresentationConvertDocumentResult> {
    try {
      const fileBase64 = await fileToBase64(file);
      return await backendRequest<PresentationConvertDocumentResult>({
        path: '/api/v1/presentation/convert-document',
        method: 'POST',
        body: {
          workspace_path: workspacePath,
          source_type: sourceType,
          filename: file.name,
          file_base64: fileBase64,
        },
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** P3.4：上传 PPTX → roundtrip 工作区（解析出可编辑 SVG + 页清单）。 */
  async roundtripImport(
    workspacePath: string,
    file: File,
  ): Promise<RoundtripImportResult> {
    try {
      const fileBase64 = await fileToBase64(file);
      const raw = await backendRequest<RoundtripImportResult>({
        path: '/api/v1/presentation/roundtrip-import',
        method: 'POST',
        body: {
          workspace_path: workspacePath,
          filename: file.name,
          file_base64: fileBase64,
        },
      });
      return {
        ...raw,
        slides: Array.isArray(raw.slides) ? raw.slides : [],
        authoring_summary: raw.authoring_summary ?? {},
        manifest: raw.manifest ?? {},
      };
    } catch (error) {
      throw handleApiError(error);
    }
  },

  /** P3.4：roundtrip 工作区 → PPTX（编辑后导出）。 */
  async roundtripExport(
    workspacePath: string,
    projectPath: string,
    filename: string,
  ): Promise<PresentationRenderResult> {
    try {
      const raw = await backendRequest<PresentationRenderResult>({
        path: '/api/v1/presentation/roundtrip-export',
        method: 'POST',
        body: {
          workspace_path: workspacePath,
          project_path: projectPath,
          filename,
        },
      });
      return normalizeResult(raw);
    } catch (error) {
      throw handleApiError(error);
    }
  },
};

async function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result as string;
      const commaIndex = result.indexOf(',');
      resolve(commaIndex >= 0 ? result.slice(commaIndex + 1) : result);
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}
