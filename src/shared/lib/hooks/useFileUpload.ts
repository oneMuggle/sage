import { useState, useCallback, useRef, useEffect } from 'react';

import {
  CHAT_DOCUMENT_EXTENSIONS,
  CHAT_IMAGE_MIME_TYPES,
  CHAT_NO_EXT_FILENAMES,
  MAX_ATTACHMENT_COUNT,
  MAX_ATTACHMENT_SIZE,
} from '../chatAttachmentFormats';
import { translateStatic } from '../i18n/translations';

export {
  CHAT_DOCUMENT_ACCEPT,
  CHAT_DOCUMENT_EXTENSIONS,
  CHAT_IMAGE_ACCEPT,
  CHAT_IMAGE_MIME_TYPES,
  CHAT_NO_EXT_FILENAMES,
  MAX_ATTACHMENT_COUNT,
  MAX_ATTACHMENT_SIZE,
} from '../chatAttachmentFormats';

/**
 * P2: 预检单个文件是否可加入附件列表。
 *
 * - 大小 > 25MB → 'oversize'
 * - 非图片且扩展名不在 `CHAT_DOCUMENT_EXTENSIONS` → 'unsupported'
 * - 同名文件已存在 → 'duplicate'（调用方决定是否替换）
 */
export function preflightAttachment(
  file: File,
  existing: ReadonlyArray<{ name: string }>,
  kind: 'file' | 'image',
  totalCount: number,
):
  | { ok: true }
  | {
      ok: false;
      reason: 'oversize' | 'unsupported' | 'duplicate' | 'count_exceeded';
    } {
  if (totalCount >= MAX_ATTACHMENT_COUNT) return { ok: false, reason: 'count_exceeded' };
  if (file.size > MAX_ATTACHMENT_SIZE) return { ok: false, reason: 'oversize' };
  if (kind === 'file') {
    // 2026-11-24: 无点文件名（如 "Makefile"）显式走白名单；有点文件按扩展名匹配。
    // 与后端 `chat_attachment_routes.NO_EXT_FILENAMES` 同口径。
    const nameLower = file.name.toLowerCase();
    const hasDot = nameLower.includes('.');
    const ext = hasDot ? (nameLower.split('.').pop() ?? '') : nameLower;
    const isNoExtAllowed = !hasDot && CHAT_NO_EXT_FILENAMES.has(nameLower);
    if (!ext || (!CHAT_DOCUMENT_EXTENSIONS.has(ext) && !isNoExtAllowed)) {
      return { ok: false, reason: 'unsupported' };
    }
  } else if (!CHAT_IMAGE_MIME_TYPES.has(file.type)) {
    return { ok: false, reason: 'unsupported' };
  }
  if (existing.some((e) => e.name === file.name)) {
    return { ok: false, reason: 'duplicate' };
  }
  return { ok: true };
}

/** 2026-12-15: 长文本粘贴转文本附件阈值（与 ZCode/pi 的 paste-to-attachment 对齐）。 */
export const LONG_PASTE_CHAR_THRESHOLD = 2000;
export const LONG_PASTE_LINE_THRESHOLD = 20;

export function shouldConvertPasteToAttachment(text: string): boolean {
  if (!text.trim()) return false;
  if (text.length >= LONG_PASTE_CHAR_THRESHOLD) return true;
  return text.split('\n').length >= LONG_PASTE_LINE_THRESHOLD;
}

/** 生成不与已有附件重名的文本附件名：`<base>.txt` → `<base>-2.txt` → … */
export function buildPastedTextFileName(
  existing: ReadonlyArray<{ name: string }>,
  baseName: string,
): string {
  const names = new Set(existing.map((e) => e.name));
  let candidate = `${baseName}.txt`;
  let n = 2;
  while (names.has(candidate)) {
    candidate = `${baseName}-${n}.txt`;
    n += 1;
  }
  return candidate;
}

export interface AttachedFile {
  name: string;
  size: number;
  type: string;
  dataUrl?: string;
  /**
   * P1 (2026-11-04): 选中即上传得到的 media id（Electron 环境）。
   * 无 electronAPI 时保持 undefined，由发送路径兜底上传（向后兼容）。
   */
  mediaId?: string;
  /** P1: 上传状态；无 electronAPI 时停留在 'ready'。 */
  status?: 'reading' | 'ready' | 'uploading' | 'uploaded' | 'failed';
  /** P1: 上传失败原因（仅 status='failed' 时）。 */
  reason?: string;
  /** P1: 内部标识，用于异步上传完成时精确更新对应条目。 */
  id?: string;
}

interface UseFileUploadReturn {
  files: AttachedFile[];
  images: AttachedFile[];
  addFile: (file: File) => void;
  addImage: (file: File) => void;
  removeFile: (index: number) => void;
  removeImage: (index: number) => void;
  clearAll: () => void;
  /** U13: 剪贴板粘贴图片/文件（无文件且非超长文本时放行为默认粘贴文本） */
  handlePaste: (e: React.ClipboardEvent) => void;
}

export function useFileUpload(): UseFileUploadReturn {
  const [files, setFiles] = useState<AttachedFile[]>([]);
  const [images, setImages] = useState<AttachedFile[]>([]);

  // P2 (2026-11-04): preflight 需要在 addFile/addImage 内读取"当前"条数,
  // 而 setState 是异步的, 直接读 state 会拿到闭包里的陈旧值 ——
  // 用 ref 保存最新值, 供 preflight 同步查询。
  const filesRef = useRef<AttachedFile[]>([]);
  const imagesRef = useRef<AttachedFile[]>([]);
  useEffect(() => {
    filesRef.current = files;
  }, [files]);
  useEffect(() => {
    imagesRef.current = images;
  }, [images]);

  /** 新建一个 status='ready' 的占位条目（dataUrl 异步回填）。 */
  const makeReadyStub = (file: File): AttachedFile => ({
    id: crypto.randomUUID(),
    name: file.name,
    size: file.size,
    type: file.type,
    status: 'ready',
  });

  /**
   * 创建 FileReader：成功 → 写入 dataUrl 并触发 afterLoad 回调（用于启动 eager 上传）；
   * 失败 → 把对应条目标为 failed + reason=read_failed（避免 chip 卡在 ready）。
   */
  const readAsDataURLWithStatus = (
    file: File,
    stubId: string,
    setTarget: React.Dispatch<React.SetStateAction<AttachedFile[]>>,
    afterLoad?: () => void,
  ) => {
    const reader = new FileReader();
    reader.onload = () => {
      setTarget((prev) =>
        prev.map((f) => (f.id === stubId ? { ...f, dataUrl: reader.result as string } : f)),
      );
      afterLoad?.();
    };
    reader.onerror = () => {
      setTarget((prev) =>
        prev.map((f) => (f.id === stubId ? { ...f, status: 'failed', reason: 'read_failed' } : f)),
      );
    };
    reader.readAsDataURL(file);
  };

  /** 触发 P1 选中即上传（仅 Electron 环境）；失败时把该条目标为 failed。 */
  const startEagerUpload = (
    file: File,
    id: string,
    setTarget: React.Dispatch<React.SetStateAction<AttachedFile[]>>,
  ) => {
    const upload = window.electronAPI?.media?.uploadAttachment;
    if (!upload) return;
    const contentType = file.type || 'application/octet-stream';
    setTarget((prev) => prev.map((f) => (f.id === id ? { ...f, status: 'uploading' } : f)));
    void (async () => {
      try {
        const buffer = await file.arrayBuffer();
        const res = (await upload(buffer, file.name, contentType)) as
          | { media_ref?: { id?: string } }
          | undefined;
        const mediaId = res?.media_ref?.id;
        if (!mediaId) throw new Error('上传响应缺少 media_ref.id');
        setTarget((prev) =>
          prev.map((f) => (f.id === id ? { ...f, status: 'uploaded', mediaId } : f)),
        );
      } catch (err) {
        setTarget((prev) =>
          prev.map((f) =>
            f.id === id
              ? {
                  ...f,
                  status: 'failed',
                  reason: err instanceof Error ? err.message : String(err),
                }
              : f,
          ),
        );
      }
    })();
  };

  const addFile = useCallback((file: File) => {
    // P2 (2026-11-04): 预检 —— 大小/扩展名/数量/重复名在 selection 阶段就失败，
    // 用红标 chip 显示原因，而不是上传后才 toast。
    const current = [...filesRef.current, ...imagesRef.current];
    const check = preflightAttachment(file, current, 'file', current.length);
    if (!check.ok) {
      if (check.reason === 'duplicate') {
        // 同名文件替换 —— 主流应用行为。避免在 setState updater 内产生副作用
        // （StrictMode 会双调用 updater），FileReader 放在外面。
        const stub = makeReadyStub(file);
        // ref 同步更新：一次 drop 多个文件时 addFile 会在同一批次内连续调用，
        // 而 filesRef 的 effect 同步要等渲染后才执行 —— 只依赖 effect 会让
        // 批次内每次预检都读到陈旧计数，绕过数量上限。
        filesRef.current = [...filesRef.current.filter((f) => f.name !== file.name), stub];
        setFiles((prev) => [...prev.filter((f) => f.name !== file.name), stub]);
        readAsDataURLWithStatus(file, stub.id as string, setFiles, () =>
          startEagerUpload(file, stub.id as string, setFiles),
        );
        return;
      }
      const failedEntry: AttachedFile = {
        id: crypto.randomUUID(),
        name: file.name,
        size: file.size,
        type: file.type,
        status: 'failed',
        reason: check.reason,
      };
      filesRef.current = [...filesRef.current, failedEntry];
      setFiles((prev) => [...prev, failedEntry]);
      return;
    }
    const stub = makeReadyStub(file);
    filesRef.current = [...filesRef.current, stub];
    setFiles((prev) => [...prev, stub]);
    readAsDataURLWithStatus(file, stub.id as string, setFiles, () =>
      startEagerUpload(file, stub.id as string, setFiles),
    );
  }, []);

  const addImage = useCallback((file: File) => {
    // 非图片静默忽略 —— 与旧实现一致（图片通道只接受 image/*）。
    if (!file.type.startsWith('image/')) return;
    const current = [...filesRef.current, ...imagesRef.current];
    const check = preflightAttachment(file, current, 'image', current.length);
    if (!check.ok) {
      if (check.reason === 'duplicate') {
        const stub = makeReadyStub(file);
        // ref 同步更新 —— 与 addFile 同因，避免批次内预检读到陈旧计数。
        imagesRef.current = [...imagesRef.current.filter((f) => f.name !== file.name), stub];
        setImages((prev) => [...prev.filter((f) => f.name !== file.name), stub]);
        readAsDataURLWithStatus(file, stub.id as string, setImages);
        return;
      }
      const failedEntry: AttachedFile = {
        id: crypto.randomUUID(),
        name: file.name,
        size: file.size,
        type: file.type,
        status: 'failed',
        reason: check.reason,
      };
      imagesRef.current = [...imagesRef.current, failedEntry];
      setImages((prev) => [...prev, failedEntry]);
      return;
    }
    const stub = makeReadyStub(file);
    imagesRef.current = [...imagesRef.current, stub];
    setImages((prev) => [...prev, stub]);
    readAsDataURLWithStatus(file, stub.id as string, setImages);
  }, []);

  const removeFile = useCallback((index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index));
  }, []);

  const removeImage = useCallback((index: number) => {
    setImages((prev) => prev.filter((_, i) => i !== index));
  }, []);

  const clearAll = useCallback(() => {
    setFiles([]);
    setImages([]);
  }, []);

  // U13 (对标增强第二轮批次 B): 剪贴板粘贴图片 — 与按钮上传同管道
  // (G6 images 附件)。剪贴板无文件时保持默认文本粘贴（2026-12-15 起超阈值
  // 文本转为 .txt 附件，见下）。
  // P2 (2026-11-04): 扩展为粘贴任意文件（非图片走 addFile 文档通道）。
  // 2026-12-15 (UI 优化批次 2 / P1-9): 无文件但文本超阈值（≥2000 字或 ≥20 行）
  // 时转成 .txt 附件走既有附件管道，避免大段文本灌满输入框。
  const handlePaste = useCallback(
    (e: React.ClipboardEvent) => {
      const items = Array.from(e.clipboardData?.items ?? []);
      const pastedFiles = items
        .filter((item) => item.kind === 'file')
        .map((item) => item.getAsFile())
        .filter((file): file is File => file !== null);
      if (pastedFiles.length === 0) {
        const clipboard = e.clipboardData;
        const text =
          clipboard && typeof clipboard.getData === 'function'
            ? (clipboard.getData('text/plain') ?? '')
            : '';
        if (shouldConvertPasteToAttachment(text)) {
          const existing = [...filesRef.current, ...imagesRef.current];
          const baseName = translateStatic('chat.pasted_text_attachment_name');
          const name = buildPastedTextFileName(existing, baseName);
          const file = new File([text], name, { type: 'text/plain' });
          // 预检失败（附件已满 10 个 / 超 25MB）时保持默认文本粘贴 ——
          // 不能先 preventDefault 再丢内容（用户粘贴的文本不可恢复）。
          if (preflightAttachment(file, existing, 'file', existing.length).ok) {
            e.preventDefault();
            addFile(file);
          }
        }
        return;
      }
      e.preventDefault();
      pastedFiles.forEach((file) => {
        if (file.type.startsWith('image/')) addImage(file);
        else addFile(file);
      });
    },
    [addFile, addImage],
  );

  return {
    files,
    images,
    addFile,
    addImage,
    removeFile,
    removeImage,
    clearAll,
    handlePaste,
  };
}

export function formatFileUploadSummary(
  files: AttachedFile[] = [],
  images: AttachedFile[] = [],
  isDragOver = false,
): string {
  /* v8 ignore start */
  const safeFiles = Array.isArray(files) ? files : [];
  const safeImages = Array.isArray(images) ? images : [];
  const totalBytes = [...safeFiles, ...safeImages].reduce((acc, f) => acc + (f.size || 0), 0);
  const state = isDragOver ? 'drag-over' : 'idle';
  /* v8 ignore stop */
  return `upload: ${safeFiles.length} files · ${safeImages.length} images · ${totalBytes} B · ${state}`;
}

export function formatFileUploadJson(
  files: AttachedFile[] = [],
  images: AttachedFile[] = [],
  isDragOver = false,
): string {
  /* v8 ignore start */
  const safeFiles = Array.isArray(files) ? files : [];
  const safeImages = Array.isArray(images) ? images : [];
  const totalBytes = [...safeFiles, ...safeImages].reduce((acc, f) => acc + (f.size || 0), 0);
  /* v8 ignore stop */
  return JSON.stringify(
    {
      fileCount: safeFiles.length,
      imageCount: safeImages.length,
      totalBytes,
      isDragOver: Boolean(isDragOver),
      supportedExtensionCount: CHAT_DOCUMENT_EXTENSIONS.size,
    },
    null,
    2,
  );
}

export function auditUseFileUploadGovernance(): string {
  return JSON.stringify(
    {
      schema: 'sage.shared.lib.hooks.use_file_upload.governance.v1',
      phase: 'P181',
      supportedExtensionCount: CHAT_DOCUMENT_EXTENSIONS.size,
      idleSummary: formatFileUploadSummary([], [], false),
    },
    null,
    2,
  );
}
