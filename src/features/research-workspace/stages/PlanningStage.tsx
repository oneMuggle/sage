/**
 * 规划阶段（第 3 阶段）：章节大纲编辑器。
 *
 * 大纲按项目持久化到后端（打开项目时装载、编辑后防抖保存，见 store），支持：
 * - 三级章节层级、上下移动排序
 * - 行内重命名 / 删除
 * - 一键插入标准论文章节骨架
 */

import { ArrowDown, ArrowUp, Pencil, Trash2 } from 'lucide-react';
import { memo, useState, type ReactNode } from 'react';

import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore, type OutlineItem } from '../researchWorkspaceStore';

const DEFAULT_SECTIONS: Array<{ title: string; level: 1 | 2 | 3 }> = [
  { title: '摘要', level: 1 },
  { title: '引言', level: 1 },
  { title: '相关工作', level: 1 },
  { title: '方法', level: 1 },
  { title: '实验与结果', level: 1 },
  { title: '讨论', level: 1 },
  { title: '结论', level: 1 },
];

export const PlanningStage = memo(function PlanningStage() {
  const outline = useResearchWorkspaceStore((s) => s.outline);
  const addOutlineItem = useResearchWorkspaceStore((s) => s.addOutlineItem);
  const updateOutlineItem = useResearchWorkspaceStore((s) => s.updateOutlineItem);
  const removeOutlineItem = useResearchWorkspaceStore((s) => s.removeOutlineItem);
  const moveOutlineItem = useResearchWorkspaceStore((s) => s.moveOutlineItem);

  const [title, setTitle] = useState('');
  const [level, setLevel] = useState<1 | 2 | 3>(1);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState('');

  const handleAdd = () => {
    if (!title.trim()) return;
    addOutlineItem(title, level);
    setTitle('');
  };

  const handleSeed = () => {
    for (const section of DEFAULT_SECTIONS) {
      addOutlineItem(section.title, section.level);
    }
  };

  const startEdit = (item: OutlineItem) => {
    setEditingId(item.id);
    setEditingTitle(item.title);
  };

  const commitEdit = () => {
    if (editingId && editingTitle.trim()) {
      updateOutlineItem(editingId, editingTitle.trim());
    }
    setEditingId(null);
  };

  const actions = (
    <>
      <span className="text-xs text-text-muted">{outline.length} 节</span>
      <button
        className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover"
        onClick={handleSeed}
      >
        插入标准章节
      </button>
    </>
  );

  return (
    <StageShell
      title="研究规划"
      description="编排论文章节结构，作为写作阶段的骨架。"
      actions={actions}
    >
      <div className="flex items-center gap-2 border-b border-border px-4 py-2">
        <input
          className="w-72 rounded border border-border bg-surface px-2 py-1 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="新章节标题..."
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              handleAdd();
            }
          }}
        />
        <select
          className="rounded border border-border bg-surface px-2 py-1 text-sm text-text"
          value={level}
          onChange={(e) => setLevel(Number(e.target.value) as 1 | 2 | 3)}
        >
          <option value={1}>一级</option>
          <option value={2}>二级</option>
          <option value={3}>三级</option>
        </select>
        <button
          className="rounded bg-primary px-2 py-1 text-xs text-white disabled:opacity-50"
          disabled={!title.trim()}
          onClick={handleAdd}
        >
          添加
        </button>
      </div>

      <div className="flex-1 overflow-y-auto px-4 py-2">
        {outline.length === 0 ? (
          <p className="py-6 text-center text-sm text-text-muted">
            大纲为空。手动添加章节，或点击「插入标准章节」快速开始。
          </p>
        ) : (
          <ul className="space-y-1">
            {outline.map((item, index) => (
              <li
                key={item.id}
                className="group flex items-center gap-2 rounded border border-border bg-surface px-2 py-1.5"
                style={{ marginLeft: `${(item.level - 1) * 20}px` }}
              >
                <span className="w-8 shrink-0 text-xs text-text-muted">L{item.level}</span>
                {editingId === item.id ? (
                  <input
                    className="min-w-0 flex-1 rounded border border-border bg-bg px-1.5 py-0.5 text-sm text-text focus:outline-none focus:ring-1 focus:ring-primary"
                    value={editingTitle}
                    autoFocus
                    onChange={(e) => setEditingTitle(e.target.value)}
                    onBlur={commitEdit}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') commitEdit();
                      if (e.key === 'Escape') setEditingId(null);
                    }}
                  />
                ) : (
                  <span className="min-w-0 flex-1 truncate text-sm text-text">{item.title}</span>
                )}
                <div className="flex shrink-0 items-center gap-1 opacity-0 group-hover:opacity-100">
                  <IconButton
                    title="上移"
                    disabled={index === 0}
                    onClick={() => moveOutlineItem(item.id, -1)}
                  >
                    <ArrowUp size={14} />
                  </IconButton>
                  <IconButton
                    title="下移"
                    disabled={index === outline.length - 1}
                    onClick={() => moveOutlineItem(item.id, 1)}
                  >
                    <ArrowDown size={14} />
                  </IconButton>
                  <IconButton title="重命名" onClick={() => startEdit(item)}>
                    <Pencil size={14} />
                  </IconButton>
                  <IconButton title="删除" onClick={() => removeOutlineItem(item.id)}>
                    <Trash2 size={14} className="text-error" />
                  </IconButton>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
      <StageGateBar
        confirmLabel="确认大纲，进入写作阶段"
        disabledReason={outline.length === 0 ? '大纲为空' : null}
      />
    </StageShell>
  );
});

function IconButton({
  title,
  disabled,
  onClick,
  children,
}: {
  title: string;
  disabled?: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      className="rounded p-1 text-text-muted hover:bg-bg-hover hover:text-text disabled:opacity-30"
      title={title}
      disabled={disabled}
      onClick={onClick}
    >
      {children}
    </button>
  );
}
