/**
 * PresentationDialog — 把一组 SVG 幻灯片交给后端确定性工程层，
 * 转成原生可编辑 PPTX，并展示质量门禁结果。
 *
 * Phase 1 不在这里做 AI 创作：SVG 由对话/智能体产出后，用户以文件或
 * 粘贴方式导入本对话框。后端契约见 backend/api/presentation_routes.py：
 * POST /api/v1/presentation/render-svgs。
 */

import { FileImage, FileText, Plus, Trash2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

import { presentationApi } from '../../shared/api/presentationApi';
import type {
  PresentationConvertDocumentResult,
  PresentationEnvironment,
  PresentationMotion,
  PresentationNarration,
  PresentationRenderResult,
  PresentationTemplate,
  PresentationTemplateKind,
  PresentationTransition,
  PresentationTtsProvider,
} from '../../shared/api/presentationApi';
import { Button } from '../../shared/ui/Button';
import { Modal } from '../../shared/ui/Modal';
import { useTaskCenterStore } from '../task-center/taskCenterStore';

import { QualityReport } from './QualityReport';

const TASK_ID = 'presentation:render';
const DEFAULT_FILENAME = 'presentation.pptx';

const inputClass = 'w-full px-3 py-1.5 text-sm border border-border rounded bg-surface text-text';

/** 模板选择器分组顺序与中文名。 */
const TEMPLATE_GROUPS: Array<{ kind: PresentationTemplateKind; label: string }> = [
  { kind: 'brand', label: '品牌' },
  { kind: 'style', label: '风格' },
  { kind: 'layout', label: '版式' },
  { kind: 'deck', label: '整套' },
];

/** 依赖页面结构解析的模板种类：缺少结构元数据时按扁平方式导出。 */
const STRUCTURAL_TEMPLATE_KINDS: ReadonlySet<string> = new Set(['layout', 'deck']);
const STRUCTURE_MARKER = 'data-pptx-layout';

/** 页面转场选项（与后端白名单一致）。 */
const TRANSITION_OPTIONS: Array<{ value: PresentationTransition; label: string }> = [
  { value: 'fade', label: '淡入淡出' },
  { value: 'push', label: '推入' },
  { value: 'wipe', label: '擦除' },
  { value: 'split', label: '分割' },
  { value: 'morph', label: '形变' },
  { value: 'zoom', label: '缩放' },
  { value: 'cut', label: '直接切换' },
  { value: 'none', label: '无转场' },
];

/** P3.2 旁白语音选项（edge-tts 中文语音子集）。 */
const VOICE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'zh-CN-XiaoxiaoNeural', label: '晓晓（女声）' },
  { value: 'zh-CN-YunxiNeural', label: '云希（男声）' },
  { value: 'zh-CN-YunjianNeural', label: '云健（男声·新闻）' },
  { value: 'zh-CN-XiaoyiNeural', label: '晓伊（女声·柔和）' },
];

/** Layer C：可选 TTS 后端（服务端白名单一致）。 */
const TTS_PROVIDER_OPTIONS: Array<{
  value: PresentationTtsProvider;
  label: string;
  hint: string;
}> = [
  { value: 'edge', label: 'edge-tts（免费在线）', hint: '微软语音，中文自然，无需 API Key' },
  { value: 'cosyvoice', label: 'CosyVoice（阿里云）', hint: '中文音色自然，需 DASHSCOPE_API_KEY' },
  { value: 'qwen', label: '通义千问（DashScope）', hint: '多语种，需 DASHSCOPE_API_KEY' },
  { value: 'elevenlabs', label: 'ElevenLabs', hint: '英文音质佳，需 ELEVENLABS_API_KEY' },
  { value: 'minimax', label: 'MiniMax', hint: '需 MINIMAX_API_KEY' },
  { value: 'openai', label: 'OpenAI TTS', hint: '多语种低延迟，需 OPENAI_API_KEY' },
];

/** 非 edge provider 的语音 ID 输入提示。 */
const VOICE_ID_PLACEHOLDER: Record<string, string> = {
  cosyvoice: 'longxiaochun / longwan 等音色名',
  qwen: 'Cherry / Serena 等音色名',
  elevenlabs: '如 21m00Tcm4TlvDq8ikWAM',
  minimax: '如 female-shaonv / male-qingse',
  openai: '如 alloy / echo / onyx',
};

/** 语速选项（edge-tts rate 格式）。 */
const RATE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '-20%', label: '较慢 (-20%)' },
  { value: '-10%', label: '稍慢 (-10%)' },
  { value: '+0%', label: '正常' },
  { value: '+10%', label: '稍快 (+10%)' },
  { value: '+20%', label: '较快 (+20%)' },
];

/** Layer B：源文档类型（与后端 SUPPORTED_SOURCE_TYPES 白名单一致）。 */
const SOURCE_TYPE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'auto', label: '自动识别' },
  { value: 'pdf', label: 'PDF' },
  { value: 'doc', label: 'Word' },
  { value: 'excel', label: 'Excel' },
  { value: 'pptx', label: 'PowerPoint' },
  { value: 'markdown', label: 'Markdown' },
  { value: 'text', label: '纯文本' },
  { value: 'web', label: '网页' },
];

interface SlideEntry {
  id: string;
  name: string;
  content: string;
  size: number;
}

export interface PresentationDialogProps {
  isOpen: boolean;
  onClose: () => void;
  workspacePath: string;
}

function ensurePptxSuffix(filename: string): string {
  const trimmed = filename.trim();
  if (!trimmed) return DEFAULT_FILENAME;
  return trimmed.toLowerCase().endsWith('.pptx') ? trimmed : `${trimmed}.pptx`;
}

function looksLikeSvg(text: string): boolean {
  return /<svg[\s>]/i.test(text);
}

function randomId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `slide-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 空串/非法输入一律视为「未设置」。 */
function parseOptionalNumber(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : undefined;
}

export function PresentationDialog({ isOpen, onClose, workspacePath }: PresentationDialogProps) {
  const [slides, setSlides] = useState<SlideEntry[]>([]);
  const [filename, setFilename] = useState(DEFAULT_FILENAME);
  const [pasteText, setPasteText] = useState('');
  const [env, setEnv] = useState<PresentationEnvironment | null>(null);
  const [envError, setEnvError] = useState<string | null>(null);
  const [envLoading, setEnvLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<PresentationRenderResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [templates, setTemplates] = useState<PresentationTemplate[]>([]);
  const [templateError, setTemplateError] = useState<string | null>(null);
  const [templatesLoading, setTemplatesLoading] = useState(false);
  const [templatesRefreshing, setTemplatesRefreshing] = useState(false);
  const [selected, setSelected] = useState<Partial<Record<PresentationTemplateKind, string>>>({});
  const [motionTransition, setMotionTransition] = useState<PresentationTransition | ''>('');
  const [transitionDuration, setTransitionDuration] = useState('');
  const [autoAdvance, setAutoAdvance] = useState('');
  const [animateElements, setAnimateElements] = useState(false);
  const [notesBySlide, setNotesBySlide] = useState<Record<string, string>>({});
  const [narrationEnabled, setNarrationEnabled] = useState(false);
  const [narrationProvider, setNarrationProvider] = useState<PresentationTtsProvider>('edge');
  const [narrationVoice, setNarrationVoice] = useState('zh-CN-XiaoxiaoNeural');
  const [narrationVoiceId, setNarrationVoiceId] = useState('');
  const [narrationRate, setNarrationRate] = useState('+0%');
  const [sourceFile, setSourceFile] = useState<File | null>(null);
  const [sourceType, setSourceType] = useState('auto');
  const [sourceDocBusy, setSourceDocBusy] = useState(false);
  const [sourceDocError, setSourceDocError] = useState<string | null>(null);
  const [sourceDocResult, setSourceDocResult] = useState<PresentationConvertDocumentResult | null>(
    null,
  );

  const registerTask = useTaskCenterStore((s) => s.registerTask);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const sourceFileInputRef = useRef<HTMLInputElement>(null);

  // 每次打开都重新自检环境（技能目录/解释器可能被移动或卸载），
  // 同时清空上一轮的产物与错误，避免残留状态误导用户。
  useEffect(() => {
    if (!isOpen) return;
    setResult(null);
    setError(null);
    setSelected({});
    setMotionTransition('');
    setTransitionDuration('');
    setAutoAdvance('');
    setAnimateElements(false);
    setNotesBySlide({});
    setNarrationEnabled(false);
    setNarrationProvider('edge');
    setNarrationVoice('zh-CN-XiaoxiaoNeural');
    setNarrationVoiceId('');
    setNarrationRate('+0%');
    setSourceFile(null);
    setSourceType('auto');
    setSourceDocError(null);
    setSourceDocResult(null);
    setEnvLoading(true);
    setEnvError(null);
    presentationApi
      .getEnvironment()
      .then(setEnv)
      .catch((e: unknown) => {
        setEnv(null);
        setEnvError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => setEnvLoading(false));

    setTemplatesLoading(true);
    setTemplateError(null);
    presentationApi
      .getTemplates()
      .then((list) => {
        setTemplates(list.templates);
        setTemplateError(list.error ?? null);
      })
      .catch((e: unknown) => {
        setTemplates([]);
        setTemplateError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => setTemplatesLoading(false));
  }, [isOpen]);

  const handleRefreshTemplates = async () => {
    setTemplatesRefreshing(true);
    try {
      const res = await presentationApi.refreshTemplates();
      if (res.available) {
        toast.success(`模板库已刷新：${res.count} 个模板`);
        const list = await presentationApi.getTemplates();
        setTemplates(list.templates);
        setTemplateError(list.error ?? null);
      } else {
        setTemplateError(res.error ?? '模板库不可用');
      }
    } catch (e) {
      setTemplateError(e instanceof Error ? e.message : String(e));
    } finally {
      setTemplatesRefreshing(false);
    }
  };

  const addSlide = (name: string, content: string, size: number) => {
    setSlides((prev) => [...prev, { id: randomId(), name, content, size }]);
  };

  const handleFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const incoming = Array.from(fileList);
    for (const file of incoming) {
      if (!file.name.toLowerCase().endsWith('.svg')) {
        toast.error(`仅支持 .svg 文件：${file.name}`);
        continue;
      }
      try {
        const text = await file.text();
        if (!looksLikeSvg(text)) {
          toast.error(`不是有效的 SVG 内容：${file.name}`);
          continue;
        }
        addSlide(file.name, text, file.size);
      } catch (e) {
        toast.error(`读取失败：${file.name}（${e instanceof Error ? e.message : String(e)}）`);
      }
    }
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const handleAddPaste = () => {
    const text = pasteText.trim();
    if (!text) return;
    if (!looksLikeSvg(text)) {
      toast.error('粘贴内容不是有效的 SVG（缺少 <svg> 标签）');
      return;
    }
    addSlide(`粘贴的幻灯片 ${slides.length + 1}`, text, new Blob([text]).size);
    setPasteText('');
  };

  const removeSlide = (id: string) => {
    setSlides((prev) => prev.filter((s) => s.id !== id));
  };

  const moveSlide = (index: number, delta: number) => {
    setSlides((prev) => {
      const target = index + delta;
      if (target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      const [item] = next.splice(index, 1);
      next.splice(target, 0, item);
      return next;
    });
  };

  const canSubmit = !busy && Boolean(workspacePath) && slides.length > 0 && env?.ready === true;

  const templateGroups = TEMPLATE_GROUPS.map((group) => ({
    ...group,
    items: templates.filter((t) => t.kind === group.kind),
  })).filter((group) => group.items.length > 0);

  const selectedTemplateIds = TEMPLATE_GROUPS.map((group) => selected[group.kind]).filter(
    (value): value is string => Boolean(value),
  );

  const structuralHint =
    slides.length > 0 &&
    selectedTemplateIds.some((id) => STRUCTURAL_TEMPLATE_KINDS.has(id.split(':')[0])) &&
    !slides.some((slide) => slide.content.includes(STRUCTURE_MARKER))
      ? '所选的版式/整套模板依赖页面的结构化元数据（data-pptx-layout），当前 SVG 未检测到，导出可能不应用其版式。'
      : null;

  /** 仅在用户真正改动动效/备注时才产出 motion；否则保持 Phase 1/2 的默认请求。 */
  const buildMotion = (): PresentationMotion | undefined => {
    const transition = motionTransition === '' ? undefined : motionTransition;
    const duration = parseOptionalNumber(transitionDuration);
    const autoAdvanceSeconds = parseOptionalNumber(autoAdvance);
    const notes = slides.map((slide) => notesBySlide[slide.id] ?? '');
    const hasNotes = notes.some((note) => note.trim().length > 0);

    if (
      transition === undefined &&
      autoAdvanceSeconds === undefined &&
      !animateElements &&
      !hasNotes
    ) {
      return undefined;
    }

    const motion: PresentationMotion = {};
    if (transition !== undefined) motion.transition = transition;
    if (transition !== undefined && transition !== 'none' && duration !== undefined) {
      motion.transition_duration = duration;
    }
    if (autoAdvanceSeconds !== undefined) motion.auto_advance = autoAdvanceSeconds;
    if (animateElements) motion.animate_elements = true;
    if (hasNotes) motion.notes = notes;
    return motion;
  };

  /** 各 TTS provider 的可用性；后端未回传时回退到 edge 的 narration_ready。 */
  const ttsAvailability = (): Record<string, boolean> =>
    env?.tts_providers ?? { edge: env?.narration_ready === true };

  const isProviderAvailable = (provider: PresentationTtsProvider): boolean =>
    ttsAvailability()[provider] === true;

  const hasAvailableProvider = TTS_PROVIDER_OPTIONS.some((opt) => isProviderAvailable(opt.value));

  /** 旁白启用且有备注时产出 narration；否则 undefined。 */
  const buildNarration = (): PresentationNarration | undefined => {
    if (!narrationEnabled) return undefined;
    const hasNotes = slides.some((slide) => (notesBySlide[slide.id] ?? '').trim().length > 0);
    if (!hasNotes) return undefined;
    const isEdge = narrationProvider === 'edge';
    return {
      provider: narrationProvider,
      voice: isEdge ? narrationVoice : '',
      ...(isEdge || !narrationVoiceId ? {} : { voice_id: narrationVoiceId }),
      rate: isEdge ? narrationRate : '+0%',
      auto_advance_by_audio: true,
    };
  };

  const handleSourceFileSelected = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    setSourceFile(fileList[0]);
    setSourceDocResult(null);
    setSourceDocError(null);
    if (sourceFileInputRef.current) sourceFileInputRef.current.value = '';
  };

  const handleConvertDocument = async () => {
    if (!sourceFile || !workspacePath) return;
    setSourceDocBusy(true);
    setSourceDocError(null);
    setSourceDocResult(null);
    try {
      const res = await presentationApi.convertDocument(workspacePath, sourceFile, sourceType);
      setSourceDocResult(res);
      toast.success('已转换为 Markdown');
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setSourceDocError(msg);
      toast.error(`转换失败：${msg}`);
    } finally {
      setSourceDocBusy(false);
    }
  };

  const handleCopyMarkdown = async () => {
    if (!sourceDocResult) return;
    try {
      await navigator.clipboard.writeText(sourceDocResult.markdown_text);
      toast.success('Markdown 已复制');
    } catch {
      toast.error('复制失败，请手动选择文本');
    }
  };

  const handleRender = async () => {
    if (!canSubmit) return;
    const outputName = ensurePptxSuffix(filename);
    const motion = buildMotion();
    const narration = buildNarration();
    setBusy(true);
    setResult(null);
    setError(null);
    registerTask(TASK_ID, 'office', '正在渲染演示文稿', '质量检查与转换');
    try {
      const res = await presentationApi.renderFromSvgs({
        workspace_path: workspacePath,
        filename: outputName,
        svg_slides: slides.map((s) => s.content),
        ...(selectedTemplateIds.length > 0 ? { template_ids: selectedTemplateIds } : {}),
        ...(motion ? { motion } : {}),
        ...(narration ? { narration } : {}),
      });
      setResult(res);
      if (res.success) {
        useTaskCenterStore.getState().completeTask(TASK_ID, 'succeeded');
        toast.success(`演示文稿已生成：${res.output_path ?? outputName}`);
      } else {
        useTaskCenterStore
          .getState()
          .completeTask(TASK_ID, 'failed', res.message || '质量门禁未通过');
        toast.error(res.message || '质量门禁未通过，未产出文件');
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      useTaskCenterStore.getState().completeTask(TASK_ID, 'failed', msg);
      toast.error(`渲染失败：${msg}`);
    } finally {
      setBusy(false);
    }
  };

  const handleClose = () => {
    if (busy) return;
    onClose();
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title="SVG → 可编辑 PPT"
      size="xl"
      footer={
        <div className="flex items-center justify-between gap-3">
          <span className="text-xs text-muted">
            {slides.length > 0 ? `已添加 ${slides.length} 页` : '尚未添加幻灯片'}
          </span>
          <div className="flex items-center gap-2">
            <Button variant="ghost" onClick={handleClose} disabled={busy}>
              取消
            </Button>
            <Button onClick={handleRender} disabled={!canSubmit}>
              {busy ? '渲染中…' : '生成 PPTX'}
            </Button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        {/* 环境自检 */}
        {envLoading ? (
          <p className="text-xs text-muted" data-testid="presentation-env-loading">
            正在检查 ppt-master 环境…
          </p>
        ) : envError ? (
          <div
            className="rounded border border-error/30 bg-error/10 px-3 py-2 text-xs text-error"
            data-testid="presentation-env-error"
          >
            环境自检失败：{envError}
          </div>
        ) : env && !env.ready ? (
          <div
            className="rounded border border-error/30 bg-error/10 px-3 py-2 text-xs text-error"
            data-testid="presentation-env-not-ready"
          >
            ppt-master 环境不可用{env.error ? `：${env.error}` : ''}
          </div>
        ) : null}

        {!workspacePath ? (
          <div
            className="rounded border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning"
            data-testid="presentation-no-workspace"
          >
            请先绑定工作区后再生成演示文稿。
          </div>
        ) : null}

        {/* 文件名 */}
        <div>
          <label className="block text-xs font-medium text-text-secondary mb-1">输出文件名</label>
          <input
            className={inputClass}
            value={filename}
            onChange={(e) => setFilename(e.target.value)}
            placeholder={DEFAULT_FILENAME}
            disabled={busy}
            data-testid="presentation-filename"
          />
        </div>

        {/* 模板库（可选） */}
        {templateGroups.length > 0 ? (
          <div className="space-y-2" data-testid="presentation-templates">
            <div className="flex items-center justify-between">
              <label className="block text-xs font-medium text-text-secondary">
                模板库（可选，每类最多一个）
              </label>
              <button
                type="button"
                className="text-xs text-muted hover:text-text disabled:opacity-40"
                onClick={() => void handleRefreshTemplates()}
                disabled={busy || templatesRefreshing}
                data-testid="presentation-templates-refresh"
              >
                {templatesRefreshing ? '刷新中…' : '刷新模板库'}
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              {templateGroups.map((group) => (
                <label key={group.kind} className="block text-xs text-text-secondary">
                  {group.label}
                  <select
                    className={`${inputClass} mt-1`}
                    value={selected[group.kind] ?? ''}
                    onChange={(e) =>
                      setSelected((prev) => ({
                        ...prev,
                        [group.kind]: e.target.value || undefined,
                      }))
                    }
                    disabled={busy}
                    data-testid={`presentation-template-${group.kind}`}
                  >
                    <option value="">不使用</option>
                    {group.items.map((item) => (
                      <option
                        key={item.template_id}
                        value={`${item.kind}:${item.template_id}`}
                        title={item.summary}
                      >
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            {structuralHint ? (
              <p className="text-xs text-warning" data-testid="presentation-template-hint">
                {structuralHint}
              </p>
            ) : null}
          </div>
        ) : templatesLoading ? (
          <p className="text-xs text-muted" data-testid="presentation-templates-loading">
            正在加载模板库…
          </p>
        ) : templateError ? (
          <p className="text-xs text-muted" data-testid="presentation-templates-error">
            模板库不可用：{templateError}
          </p>
        ) : null}

        {/* Layer B：源文档 → Markdown（转换结果复制到对话，驱动 AI 生成幻灯片） */}
        <details
          className="rounded border border-border bg-bg-subtle"
          data-testid="presentation-source-doc"
        >
          <summary className="cursor-pointer select-none px-3 py-2 text-sm text-text">
            从源文档提取内容（可选）
          </summary>
          <div className="border-t border-border p-3 space-y-2">
            <p className="text-xs text-muted">
              上传 PDF / Word / Excel / PPTX / Markdown，转换为 Markdown 后可复制到对话中，用于驱动
              AI 生成幻灯片内容。
            </p>
            <div className="flex flex-wrap items-end gap-2">
              <label className="block text-xs text-text-secondary">
                源类型
                <select
                  className={`${inputClass} mt-1`}
                  value={sourceType}
                  onChange={(e) => setSourceType(e.target.value)}
                  disabled={sourceDocBusy}
                  data-testid="presentation-source-type"
                >
                  {SOURCE_TYPE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              <input
                ref={sourceFileInputRef}
                type="file"
                accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.md,.markdown,.txt"
                className="hidden"
                onChange={(e) => handleSourceFileSelected(e.target.files)}
                data-testid="presentation-source-file-input"
              />
              <Button
                variant="secondary"
                onClick={() => sourceFileInputRef.current?.click()}
                disabled={sourceDocBusy}
              >
                <FileText className="w-4 h-4 mr-1" />
                选择源文档
              </Button>
              {sourceFile ? (
                <span className="text-xs text-muted" data-testid="presentation-source-file-name">
                  {sourceFile.name}（{formatSize(sourceFile.size)}）
                </span>
              ) : null}
              <Button
                onClick={() => void handleConvertDocument()}
                disabled={sourceDocBusy || !sourceFile || !workspacePath}
                data-testid="presentation-source-convert"
              >
                {sourceDocBusy ? '转换中…' : '转换为 Markdown'}
              </Button>
            </div>

            {sourceDocError ? (
              <div
                className="rounded border border-error/30 bg-error/10 px-3 py-2 text-xs text-error"
                data-testid="presentation-source-error"
              >
                {sourceDocError}
              </div>
            ) : null}

            {sourceDocResult ? (
              <div className="space-y-1">
                <textarea
                  className={`${inputClass} font-mono h-40 resize-y`}
                  value={sourceDocResult.markdown_text}
                  readOnly
                  data-testid="presentation-source-markdown"
                />
                <Button
                  variant="secondary"
                  onClick={() => void handleCopyMarkdown()}
                  data-testid="presentation-source-copy"
                >
                  复制 Markdown
                </Button>
              </div>
            ) : null}
          </div>
        </details>

        {/* 导入 SVG */}
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".svg,image/svg+xml"
            multiple
            className="hidden"
            onChange={(e) => void handleFiles(e.target.files)}
            data-testid="presentation-file-input"
          />
          <Button variant="secondary" onClick={() => fileInputRef.current?.click()} disabled={busy}>
            <Plus className="w-4 h-4 mr-1" />
            添加 SVG 文件
          </Button>
          <span className="text-xs text-muted">支持多选；文件按添加顺序作为幻灯片页序。</span>
        </div>

        {/* 粘贴 SVG */}
        <details className="rounded border border-border bg-bg-subtle">
          <summary className="cursor-pointer select-none px-3 py-2 text-sm text-text">
            或粘贴 SVG 源码
          </summary>
          <div className="border-t border-border p-3 space-y-2">
            <textarea
              className={`${inputClass} font-mono h-28 resize-y`}
              value={pasteText}
              onChange={(e) => setPasteText(e.target.value)}
              placeholder="<svg xmlns=…>…</svg>"
              disabled={busy}
              data-testid="presentation-paste"
            />
            <Button
              variant="secondary"
              onClick={handleAddPaste}
              disabled={busy || !pasteText.trim()}
            >
              添加为幻灯片
            </Button>
          </div>
        </details>

        {/* 幻灯片列表 */}
        {slides.length > 0 ? (
          <ul className="space-y-1" data-testid="presentation-slide-list">
            {slides.map((slide, index) => (
              <li
                key={slide.id}
                className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-1.5 text-sm"
                data-testid="presentation-slide-item"
              >
                <FileImage className="w-4 h-4 text-muted shrink-0" />
                <span className="w-6 text-xs text-muted shrink-0">{index + 1}</span>
                <span className="flex-1 truncate" title={slide.name}>
                  {slide.name}
                </span>
                <span className="text-xs text-muted shrink-0">{formatSize(slide.size)}</span>
                <button
                  className="p-1 text-muted hover:text-text disabled:opacity-40"
                  onClick={() => moveSlide(index, -1)}
                  disabled={busy || index === 0}
                  aria-label="上移"
                  type="button"
                >
                  ↑
                </button>
                <button
                  className="p-1 text-muted hover:text-text disabled:opacity-40"
                  onClick={() => moveSlide(index, 1)}
                  disabled={busy || index === slides.length - 1}
                  aria-label="下移"
                  type="button"
                >
                  ↓
                </button>
                <button
                  className="p-1 text-muted hover:text-error disabled:opacity-40"
                  onClick={() => removeSlide(slide.id)}
                  disabled={busy}
                  aria-label="移除"
                  type="button"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-muted">还没有幻灯片，请添加 SVG 文件或粘贴源码。</p>
        )}

        {/* 动效与备注（可选）：不做任何改动时导出结果与默认完全一致 */}
        <details
          className="rounded border border-border bg-bg-subtle"
          data-testid="presentation-motion"
        >
          <summary className="cursor-pointer select-none px-3 py-2 text-sm text-text">
            动效与备注（可选）
          </summary>
          <div className="border-t border-border p-3 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
              <label className="block text-xs text-text-secondary">
                页面转场
                <select
                  className={`${inputClass} mt-1`}
                  value={motionTransition}
                  onChange={(e) =>
                    setMotionTransition(e.target.value as PresentationTransition | '')
                  }
                  disabled={busy}
                  data-testid="presentation-motion-transition"
                >
                  <option value="">保持默认</option>
                  {TRANSITION_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block text-xs text-text-secondary">
                转场时长（秒，0.1–3）
                <input
                  type="number"
                  className={`${inputClass} mt-1`}
                  min={0.1}
                  max={3}
                  step={0.1}
                  value={transitionDuration}
                  onChange={(e) => setTransitionDuration(e.target.value)}
                  placeholder="留空 = 默认"
                  disabled={busy}
                  data-testid="presentation-motion-duration"
                />
              </label>
              <label className="block text-xs text-text-secondary">
                自动换片（秒/页）
                <input
                  type="number"
                  className={`${inputClass} mt-1`}
                  min={0.5}
                  step={0.5}
                  value={autoAdvance}
                  onChange={(e) => setAutoAdvance(e.target.value)}
                  placeholder="留空 = 手动换片"
                  disabled={busy}
                  data-testid="presentation-motion-auto-advance"
                />
              </label>
            </div>

            <label className="flex items-center gap-2 text-xs text-text-secondary">
              <input
                type="checkbox"
                checked={animateElements}
                onChange={(e) => setAnimateElements(e.target.checked)}
                disabled={busy}
                data-testid="presentation-motion-animate"
              />
              为顶层元素分组添加自动对象动画（进场淡入/飞入）
            </label>

            {slides.length > 0 ? (
              <div className="space-y-2">
                <span className="block text-xs font-medium text-text-secondary">
                  每页演讲者备注（写入 PowerPoint 备注栏）
                </span>
                {slides.map((slide, index) => (
                  <label
                    key={slide.id}
                    className="block text-xs text-text-secondary"
                    title={slide.name}
                  >
                    第 {index + 1} 页 · {slide.name}
                    <textarea
                      className={`${inputClass} mt-1 h-16 resize-y`}
                      value={notesBySlide[slide.id] ?? ''}
                      onChange={(e) =>
                        setNotesBySlide((prev) => ({ ...prev, [slide.id]: e.target.value }))
                      }
                      placeholder="可留空；填写后随导出写入演讲者备注"
                      disabled={busy}
                      data-testid={`presentation-motion-notes-${index}`}
                    />
                  </label>
                ))}
              </div>
            ) : (
              <p className="text-xs text-muted">添加幻灯片后可填写每页备注。</p>
            )}

            {/* P3.2/Layer C 旁白（音频） */}
            <div className="space-y-2 border-t border-border pt-3">
              <label className="flex items-center gap-2 text-xs text-text-secondary">
                <input
                  type="checkbox"
                  checked={narrationEnabled}
                  onChange={(e) => setNarrationEnabled(e.target.checked)}
                  disabled={busy || !hasAvailableProvider}
                  data-testid="presentation-narration-enabled"
                />
                为每页备注生成音频旁白
              </label>

              {!hasAvailableProvider && (
                <p
                  className="text-xs text-warning"
                  data-testid="presentation-narration-unavailable"
                >
                  旁白功能不可用：未检测到可用的 TTS 后端（edge-tts 未安装或后端环境异常）。
                </p>
              )}

              {narrationEnabled && hasAvailableProvider && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pl-6">
                  <label className="block text-xs text-text-secondary">
                    TTS 后端
                    <select
                      className={`${inputClass} mt-1`}
                      value={narrationProvider}
                      onChange={(e) =>
                        setNarrationProvider(e.target.value as PresentationTtsProvider)
                      }
                      disabled={busy}
                      data-testid="presentation-narration-provider"
                    >
                      {TTS_PROVIDER_OPTIONS.map((opt) => (
                        <option
                          key={opt.value}
                          value={opt.value}
                          disabled={!isProviderAvailable(opt.value)}
                        >
                          {opt.label}
                          {isProviderAvailable(opt.value) ? '' : '（未配置）'}
                        </option>
                      ))}
                    </select>
                  </label>
                  {narrationProvider === 'edge' ? (
                    <>
                      <label className="block text-xs text-text-secondary">
                        语音
                        <select
                          className={`${inputClass} mt-1`}
                          value={narrationVoice}
                          onChange={(e) => setNarrationVoice(e.target.value)}
                          disabled={busy}
                          data-testid="presentation-narration-voice"
                        >
                          {VOICE_OPTIONS.map((opt) => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="block text-xs text-text-secondary">
                        语速
                        <select
                          className={`${inputClass} mt-1`}
                          value={narrationRate}
                          onChange={(e) => setNarrationRate(e.target.value)}
                          disabled={busy}
                          data-testid="presentation-narration-rate"
                        >
                          {RATE_OPTIONS.map((opt) => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </label>
                    </>
                  ) : (
                    <label className="block text-xs text-text-secondary">
                      语音 ID
                      <input
                        className={`${inputClass} mt-1`}
                        value={narrationVoiceId}
                        onChange={(e) => setNarrationVoiceId(e.target.value)}
                        placeholder={VOICE_ID_PLACEHOLDER[narrationProvider] ?? 'provider 语音 ID'}
                        disabled={busy}
                        data-testid="presentation-narration-voice-id"
                      />
                    </label>
                  )}
                  <p className="text-xs text-muted sm:col-span-2">
                    启用旁白后，每页备注将合成为音频，PPT 按音频时长自动换片。
                  </p>
                </div>
              )}
            </div>

            <p className="text-xs text-muted">不修改此处时，导出结果与默认完全一致。</p>
          </div>
        </details>

        {/* 错误 */}
        {error ? (
          <div
            className="rounded border border-error/30 bg-error/10 px-3 py-2 text-xs text-error"
            data-testid="presentation-error"
          >
            {error}
          </div>
        ) : null}

        {/* 质量报告 */}
        {result ? (
          <QualityReport
            success={result.success}
            qualityPassed={result.quality_passed}
            blockingErrors={result.blocking_errors}
            warnings={result.warnings}
            summary={result.summary}
            message={result.message}
            outputPath={result.output_path}
            templatesApplied={result.templates_applied}
          />
        ) : null}
      </div>
    </Modal>
  );
}
