/**
 * 定稿导出阶段：格式与引文样式选择 + 后端导出（含参考文献列表）+ 本地回退。
 *
 * - 后端写作模式（存在已汇编会话）：引文样式 APA / IEEE；导出 Word（.docx）
 *   与 Markdown 均由后端把 `[cite:key]` 替换为引文并附 `## References`；
 *   PDF 走系统打印对话框（打印格式化后的 Markdown）。
 * - 本地草稿模式（无后端会话）：保留原有 Markdown 下载与打印 PDF；
 *   DOCX 与参考文献列表不可用。
 */

import { Download, FileText, Printer } from 'lucide-react';
import { memo, useEffect, useState } from 'react';

import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import {
  downloadBase64File,
  researchWritingApi,
  type CitationStyle,
  type WritingSessionView,
} from '../../../shared/api/researchWritingApi';
import { AIDisclosurePanel } from '../components/AIDisclosurePanel';
import { ProcessRecordPanel } from '../components/ProcessRecordPanel';
import { StageShell } from '../components/StageShell';
import { BilingualAbstractPanel } from '../components/writing/BilingualAbstractPanel';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

const STYLE_LABEL: Record<CitationStyle, string> = {
  apa: 'APA（作者-年份）',
  ieee: 'IEEE（数字编号）',
};

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function decodeBase64Text(base64: string): string {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return new TextDecoder().decode(bytes);
}

function openPrintWindow(title: string, content: string): void {
  const printWindow = window.open('', '_blank', 'width=800,height=900');
  if (!printWindow) return;
  printWindow.document.write(
    `<!doctype html><html><head><title>${escapeHtml(title)}</title>` +
      '<style>body{font-family:serif;max-width:720px;margin:32px auto;line-height:1.7}' +
      'pre{white-space:pre-wrap;word-break:break-word;font-family:inherit}</style>' +
      `</head><body><pre>${escapeHtml(content)}</pre></body></html>`,
  );
  printWindow.document.close();
  printWindow.focus();
  printWindow.print();
}

type BusyKind = 'markdown' | 'docx' | 'pdf' | 'abstract' | 'presentation' | null;

export const FinalizeStage = memo(function FinalizeStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const draft = useResearchWorkspaceStore((s) => s.draft);
  const pipelineUpdatedAt = useResearchWorkspaceStore((s) => s.pipelineState?.updated_at ?? '');
  const [session, setSession] = useState<WritingSessionView | null>(null);
  const [style, setStyle] = useState<CitationStyle>('apa');
  const [busy, setBusy] = useState<BusyKind>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [unknownKeys, setUnknownKeys] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    setSession(null);
    setExportError(null);
    setUnknownKeys([]);
    if (!activeProjectId) return;
    (async () => {
      try {
        const path = await projectApi.getLocation(activeProjectId);
        const sessions = await researchWritingApi.listSessions(path);
        if (cancelled) return;
        const assembled = sessions.find((item) => item.draft.trim().length > 0) ?? null;
        setSession(assembled);
      } catch {
        if (!cancelled) setSession(null);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  const backendReady = Boolean(session && session.draft.trim().length > 0);
  const hasDraft = backendReady || draft.trim().length > 0;
  const fileStem = `paper-${activeProjectId?.slice(0, 8) ?? 'draft'}`;

  const runExport = async (format: 'markdown' | 'docx') => {
    if (!session || busy) return;
    setBusy(format);
    setExportError(null);
    try {
      const result = await researchWritingApi.exportSession(session.id, { style, format });
      downloadBase64File(result.content_base64, result.filename, result.mime);
      setUnknownKeys(result.unknown_keys);
    } catch (err) {
      setExportError(err instanceof Error ? err.message : '导出失败');
    } finally {
      setBusy(null);
    }
  };

  const generateAbstract = async () => {
    if (!session || busy) return;
    setBusy('abstract');
    setExportError(null);
    try {
      setSession(await researchWritingApi.generateBilingualAbstract(session.id));
    } catch (err) {
      setExportError(err instanceof Error ? err.message : '双语摘要生成失败');
    } finally {
      setBusy(null);
    }
  };

  const generatePresentation = async (kind: 'talk' | 'poster') => {
    if (!session || busy) return;
    setBusy('presentation');
    setExportError(null);
    try {
      const result = await researchWritingApi.generatePresentation(session.id, kind);
      downloadBase64File(result.content_base64, result.filename, result.mime);
      if (activeProjectId) {
        researchPipelineApi
          .recordArtifact(activeProjectId, {
            stage: 'finalize',
            kind: 'presentation',
            metadata: { kind: result.kind, slide_count: result.slide_count },
          })
          .catch(() => {
            /* 产物登记失败不影响下载 */
          });
      }
    } catch (err) {
      setExportError(err instanceof Error ? err.message : '生成演示文稿失败');
    } finally {
      setBusy(null);
    }
  };

  const exportMarkdownLocal = () => {
    const blob = new Blob([draft], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${fileStem}.md`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const exportPdf = async () => {
    if (busy) return;
    if (backendReady && session) {
      setBusy('pdf');
      setExportError(null);
      try {
        const result = await researchWritingApi.exportSession(session.id, {
          style,
          format: 'markdown',
        });
        setUnknownKeys(result.unknown_keys);
        openPrintWindow(fileStem, decodeBase64Text(result.content_base64));
      } catch (err) {
        setExportError(err instanceof Error ? err.message : '格式化稿件失败');
      } finally {
        setBusy(null);
      }
      return;
    }
    openPrintWindow(fileStem, draft);
  };

  return (
    <StageShell
      title="定稿导出"
      description="导出最终稿件。后端写作会话支持引文格式与参考文献列表；PDF 通过系统打印对话框保存。"
    >
      <div className="flex-1 overflow-y-auto p-4">
        {!hasDraft ? (
          <p className="py-6 text-center text-sm text-text-muted">
            稿件为空，请先在「论文写作」阶段撰写内容。
          </p>
        ) : (
          <div className="mx-auto flex max-w-lg flex-col gap-3">
            <div className="rounded border border-border bg-surface p-3 text-sm text-text-muted">
              {backendReady ? (
                <>
                  会话稿件 {session?.draft.length ?? 0} 字符，导出时自动把 [cite:key]
                  替换为引文并生成 References 列表。
                </>
              ) : (
                <>
                  当前稿件 {draft.length} 字符，约 {draft.split(/\s+/).filter(Boolean).length} 词。
                </>
              )}
            </div>

            {backendReady ? (
              <div className="flex items-center gap-2 text-sm">
                <span className="text-text-muted">引文格式</span>
                {(['apa', 'ieee'] as CitationStyle[]).map((value) => (
                  <button
                    key={value}
                    type="button"
                    className={`rounded border px-2 py-1 text-xs ${
                      style === value
                        ? 'border-primary bg-primary/10 text-primary'
                        : 'border-border text-text hover:bg-bg-hover'
                    } disabled:opacity-50`}
                    onClick={() => setStyle(value)}
                    disabled={busy !== null}
                  >
                    {STYLE_LABEL[value]}
                  </button>
                ))}
              </div>
            ) : (
              <p className="rounded bg-bg-hover p-2 text-xs text-text-muted">
                未找到已汇编的后端写作会话：当前为本地草稿模式，DOCX
                与参考文献列表不可用（请先在写作阶段用后端会话汇编稿件）。
              </p>
            )}

            {backendReady && session && (session.material_gaps?.length ?? 0) > 0 && (
              <p className="rounded border border-warning/30 bg-warning/10 p-2 text-xs text-warning">
                稿件仍有 {session.material_gaps?.length} 处材料缺口（[MATERIAL GAP]）待补齐：
                {(session.material_gaps ?? []).map((gap) => gap.note || gap.snippet).join('；')}
              </p>
            )}

            {exportError && (
              <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">
                {exportError}
              </p>
            )}
            {unknownKeys.length > 0 && (
              <p className="rounded border border-warning/30 bg-warning/10 p-2 text-xs text-warning">
                以下引用 key 不在文献池中，未生成参考文献条目：{unknownKeys.join(', ')}
              </p>
            )}

            {backendReady ? (
              <>
                <button
                  className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
                  onClick={() => void runExport('docx')}
                  disabled={busy !== null}
                >
                  <FileText size={16} />
                  {busy === 'docx' ? '正在生成 Word…' : '导出 Word（.docx，含参考文献）'}
                </button>
                <button
                  className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
                  onClick={() => void runExport('markdown')}
                  disabled={busy !== null}
                >
                  <Download size={16} />
                  {busy === 'markdown' ? '正在生成 Markdown…' : '导出 Markdown（含参考文献）'}
                </button>
                <button
                  className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
                  onClick={() => void generatePresentation('talk')}
                  disabled={busy !== null}
                >
                  <FileText size={16} />
                  {busy === 'presentation' ? '正在生成 PPT…' : '生成汇报 PPT（.pptx）'}
                </button>
                <button
                  className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
                  onClick={() => void generatePresentation('poster')}
                  disabled={busy !== null}
                >
                  <FileText size={16} />
                  {busy === 'presentation' ? '正在生成 PPT…' : '生成海报 PPT（单页 .pptx）'}
                </button>
              </>
            ) : (
              <button
                className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
                onClick={exportMarkdownLocal}
                disabled={busy !== null}
              >
                <Download size={16} />
                导出 Markdown（.md）
              </button>
            )}
            <button
              className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover disabled:opacity-50"
              onClick={() => void exportPdf()}
              disabled={busy !== null}
            >
              <Printer size={16} />
              {busy === 'pdf' ? '正在准备打印稿…' : '导出 PDF（系统打印对话框）'}
            </button>
            {backendReady && session && (
              <BilingualAbstractPanel
                abstract={session.bilingual_abstract}
                busy={busy === 'abstract'}
                disabled={busy !== null}
                onGenerate={() => void generateAbstract()}
              />
            )}
            {backendReady && session && (
              <AIDisclosurePanel sessionId={session.id} disabled={busy !== null} />
            )}
          </div>
        )}
        {activeProjectId && (
          <div className="mx-auto mt-3 max-w-lg">
            <ProcessRecordPanel
              key={`${activeProjectId}-${pipelineUpdatedAt}`}
              projectId={activeProjectId}
            />
          </div>
        )}
      </div>
    </StageShell>
  );
});
