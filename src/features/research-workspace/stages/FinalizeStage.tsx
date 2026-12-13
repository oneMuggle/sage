/**
 * 定稿导出阶段：Markdown 下载 / PDF 打印 / DOCX（暂未支持）。
 *
 * 稿源为 store.draft（写作阶段的本地稿件）。
 */

import { Download, FileText, Printer } from 'lucide-react';
import { memo } from 'react';

import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export const FinalizeStage = memo(function FinalizeStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const draft = useResearchWorkspaceStore((s) => s.draft);

  const hasDraft = draft.trim().length > 0;
  const fileStem = `paper-${activeProjectId?.slice(0, 8) ?? 'draft'}`;

  const exportMarkdown = () => {
    const blob = new Blob([draft], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${fileStem}.md`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const exportPdf = () => {
    const printWindow = window.open('', '_blank', 'width=800,height=900');
    if (!printWindow) return;
    printWindow.document.write(
      `<!doctype html><html><head><title>${escapeHtml(fileStem)}</title>` +
        '<style>body{font-family:serif;max-width:720px;margin:32px auto;line-height:1.7}' +
        'pre{white-space:pre-wrap;word-break:break-word;font-family:inherit}</style>' +
        `</head><body><pre>${escapeHtml(draft)}</pre></body></html>`,
    );
    printWindow.document.close();
    printWindow.focus();
    printWindow.print();
  };

  return (
    <StageShell
      title="定稿导出"
      description="导出最终稿件。Markdown 可直接下载；PDF 通过系统打印对话框保存。"
    >
      <div className="flex-1 overflow-y-auto p-4">
        {!hasDraft ? (
          <p className="py-6 text-center text-sm text-text-muted">
            稿件为空，请先在「论文写作」阶段撰写内容。
          </p>
        ) : (
          <div className="mx-auto flex max-w-lg flex-col gap-3">
            <div className="rounded border border-border bg-surface p-3 text-sm text-text-muted">
              当前稿件 {draft.length} 字符，约 {draft.split(/\s+/).filter(Boolean).length} 词。
            </div>
            <button
              className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover"
              onClick={exportMarkdown}
            >
              <Download size={16} />
              导出 Markdown（.md）
            </button>
            <button
              className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2 text-sm text-text hover:bg-bg-hover"
              onClick={exportPdf}
            >
              <Printer size={16} />
              导出 PDF（系统打印对话框）
            </button>
            <button
              className="flex cursor-not-allowed items-center gap-2 rounded border border-border px-3 py-2 text-sm text-text-muted opacity-60"
              disabled
              title="后端暂未提供论文 DOCX 导出接口"
            >
              <FileText size={16} />
              导出 DOCX（暂未支持）
            </button>
          </div>
        )}
      </div>
    </StageShell>
  );
});
