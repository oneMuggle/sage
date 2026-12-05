/**
 * 写作阶段（第 4 阶段）：Markdown 稿件编辑器 + 实时预览。
 *
 * 稿件为工作区本地态（后端暂无稿件读写 API），支持：
 * - 编辑 / 分屏 / 预览三档视图
 * - 从大纲一键生成 Markdown 骨架
 * - 字数统计与实时渲染（复用共享 Markdown 组件）
 */

import { memo, useMemo, useState } from 'react';

import { Markdown } from '../../../widgets/markdown/Markdown';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

type ViewMode = 'split' | 'edit' | 'preview';

const VIEW_LABEL: Record<ViewMode, string> = {
  split: '分屏',
  edit: '编辑',
  preview: '预览',
};

export const WritingStage = memo(function WritingStage() {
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

  const handleGenerateSkeleton = () => {
    if (outline.length === 0) return;
    if (draft.trim() && !window.confirm('将覆盖当前草稿，确认根据大纲重新生成？')) return;
    const skeleton = outline
      .map((item) => {
        const heading = '#'.repeat(Math.min(item.level, 6));
        return `${heading} ${item.title}\n\n`;
      })
      .join('');
    setDraft(skeleton);
  };

  const actions = (
    <>
      <span className="text-xs text-text-muted">{wordCount} 字</span>
      <button
        className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
        disabled={outline.length === 0}
        onClick={handleGenerateSkeleton}
      >
        从大纲生成骨架
      </button>
      <div className="flex rounded border border-border">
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
    </>
  );

  return (
    <StageShell
      title="论文写作"
      description="以 Markdown 撰写论文正文，右侧实时预览渲染效果。"
      actions={actions}
    >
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
      <StageGateBar
        confirmLabel="确认草稿，进入完整性自检"
        disabledReason={draft.trim() ? null : '稿件为空，无法进入完整性检查'}
      />
    </StageShell>
  );
});
