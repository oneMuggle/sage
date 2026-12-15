/**
 * 写作阶段回退编辑器：本地 Markdown 草稿（后端分节写作不可用时使用）。
 *
 * 原 WritingStage 的本地编辑器逻辑拆分而来（win7 / 未配置 LLM 时回退）。
 */

import { memo, useMemo, useState } from 'react';

import { confirmDialog } from '../../../../shared/ui/ConfirmDialog/confirmService';
import { Markdown } from '../../../../widgets/markdown/Markdown';
import { useResearchWorkspaceStore } from '../../researchWorkspaceStore';

type ViewMode = 'split' | 'edit' | 'preview';

const VIEW_LABEL: Record<ViewMode, string> = {
  split: '分屏',
  edit: '编辑',
  preview: '预览',
};

export const LegacyDraftEditor = memo(function LegacyDraftEditor() {
  const draft = useResearchWorkspaceStore((s) => s.draft);
  const setDraft = useResearchWorkspaceStore((s) => s.setDraft);
  const outline = useResearchWorkspaceStore((s) => s.outline);

  const [view, setView] = useState<ViewMode>('split');

  const wordCount = useMemo(() => {
    const cjk = (draft.match(/[一-鿿]/g) ?? []).length;
    const words = draft
      .replace(/[一-鿿]/g, ' ')
      .split(/\s+/)
      .filter(Boolean).length;
    return cjk + words;
  }, [draft]);

  const handleGenerateSkeleton = async () => {
    if (outline.length === 0) return;
    if (draft.trim()) {
      const ok = await confirmDialog({
        title: '将覆盖当前草稿，确认根据大纲重新生成？',
        danger: true,
      });
      if (!ok) return;
    }
    const skeleton = outline
      .map((item) => {
        const heading = '#'.repeat(Math.min(item.level, 6));
        return `${heading} ${item.title}\n\n`;
      })
      .join('');
    setDraft(skeleton);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b border-border px-4 py-2">
        <span className="text-xs text-text-muted">{wordCount} 字</span>
        <span className="text-xs text-text-muted">本地草稿模式（后端分节写作不可用）</span>
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          disabled={outline.length === 0}
          onClick={handleGenerateSkeleton}
        >
          从大纲生成骨架
        </button>
        <div className="ml-auto flex rounded border border-border">
          {(Object.keys(VIEW_LABEL) as ViewMode[]).map((mode) => (
            <button
              key={mode}
              className={`px-2 py-1 text-xs ${
                view === mode ? 'bg-primary/10 text-primary' : 'text-text-muted hover:bg-bg-hover'
              }`}
              onClick={() => setView(mode)}
            >
              {VIEW_LABEL[mode]}
            </button>
          ))}
        </div>
      </div>
      <div className="flex min-h-0 flex-1">
        {view !== 'preview' && (
          <textarea
            className={`h-full resize-none bg-bg p-4 font-mono text-sm text-text placeholder:text-text-muted focus:outline-none ${
              view === 'split' ? 'w-1/2 border-r border-border' : 'flex-1'
            }`}
            placeholder="开始撰写论文正文...&#10;&#10;支持 Markdown 语法：# 标题、**加粗**、- 列表、$公式$ 等。"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
        )}
        {view !== 'edit' && (
          <div className={`h-full overflow-y-auto p-4 ${view === 'split' ? 'w-1/2' : 'flex-1'}`}>
            {draft.trim() ? (
              <Markdown content={draft} tier="minimal" />
            ) : (
              <p className="text-sm text-text-muted">预览区 — 在左侧输入 Markdown 内容。</p>
            )}
          </div>
        )}
      </div>
    </div>
  );
});
