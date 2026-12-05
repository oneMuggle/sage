/**
 * 文献阶段（第 2 阶段）：项目资料库管理与筛选。
 *
 * 数据来自 projectApi.listMaterials（项目资料表），支持：
 * - 关键词本地筛选 + 启用状态过滤
 * - 单条资料启用/停用（受控上下文开关）
 * - 粘贴添加 / 删除资料
 */

import { memo, useEffect, useMemo, useState } from 'react';

import type { ProjectMaterial } from '../../../shared/api/projectApi';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

const STATUS_LABEL: Record<ProjectMaterial['status'], string> = {
  pending_index: '索引中',
  ready: '就绪',
  failed: '失败',
};

const STATUS_CLASS: Record<ProjectMaterial['status'], string> = {
  pending_index: 'text-text-muted',
  ready: 'text-success',
  failed: 'text-error',
};

type FilterValue = 'all' | 'enabled' | 'disabled';

function materialTitle(material: ProjectMaterial): string {
  const firstLine = material.content
    .split('\n')
    .map((line) => line.replace(/^[#>\-*\s]+/, '').trim())
    .find((line) => line.length > 0);
  return (firstLine ?? '未命名资料').slice(0, 80);
}

function materialSnippet(material: ProjectMaterial): string {
  const text = material.content.replace(/\s+/g, ' ').trim();
  return text.length > 160 ? `${text.slice(0, 160)}…` : text;
}

export const LiteratureStage = memo(function LiteratureStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const materials = useResearchWorkspaceStore((s) => s.materials);
  const loading = useResearchWorkspaceStore((s) => s.materialsLoading);
  const error = useResearchWorkspaceStore((s) => s.materialsError);
  const loadMaterials = useResearchWorkspaceStore((s) => s.loadMaterials);
  const setMaterialEnabled = useResearchWorkspaceStore((s) => s.setMaterialEnabled);
  const addMaterial = useResearchWorkspaceStore((s) => s.addMaterial);
  const removeMaterial = useResearchWorkspaceStore((s) => s.removeMaterial);

  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<FilterValue>('all');
  const [composerOpen, setComposerOpen] = useState(false);

  useEffect(() => {
    if (activeProjectId) void loadMaterials();
  }, [activeProjectId, loadMaterials]);

  const visible = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    return materials.filter((material) => {
      const enabled = material.enabled ?? true;
      if (filter === 'enabled' && !enabled) return false;
      if (filter === 'disabled' && enabled) return false;
      if (!keyword) return true;
      return (
        materialTitle(material).toLowerCase().includes(keyword) ||
        material.content.toLowerCase().includes(keyword)
      );
    });
  }, [materials, query, filter]);

  const enabledCount = materials.filter((m) => m.enabled ?? true).length;

  const actions = (
    <>
      <span className="text-xs text-text-muted">
        {enabledCount}/{materials.length} 启用
      </span>
      <button
        className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover"
        onClick={() => void loadMaterials()}
        disabled={loading}
      >
        刷新
      </button>
      <button
        className="rounded bg-primary px-2 py-1 text-xs text-white disabled:opacity-50"
        onClick={() => setComposerOpen((open) => !open)}
      >
        {composerOpen ? '收起' : '添加资料'}
      </button>
    </>
  );

  return (
    <StageShell
      title="文献调研"
      description="管理项目文献资料，控制哪些资料注入后续阶段的上下文。"
      actions={actions}
    >
      {error && (
        <div className="border-b border-error/30 bg-error/5 px-4 py-2 text-sm text-error">
          {error}
        </div>
      )}

      {composerOpen && <MaterialComposer onSubmit={addMaterial} />}

      <div className="flex items-center gap-2 border-b border-border px-4 py-2">
        <input
          className="w-64 rounded border border-border bg-surface px-2 py-1 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="搜索标题或正文..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <select
          className="rounded border border-border bg-surface px-2 py-1 text-sm text-text"
          value={filter}
          onChange={(e) => setFilter(e.target.value as FilterValue)}
        >
          <option value="all">全部</option>
          <option value="enabled">已启用</option>
          <option value="disabled">已停用</option>
        </select>
        <span className="text-xs text-text-muted">{visible.length} 条</span>
      </div>

      <div className="flex-1 overflow-y-auto px-4 py-2">
        {loading && materials.length === 0 ? (
          <p className="py-6 text-center text-sm text-text-muted">加载中...</p>
        ) : visible.length === 0 ? (
          <p className="py-6 text-center text-sm text-text-muted">
            {materials.length === 0 ? '尚无文献资料，点击「添加资料」开始。' : '没有匹配的资料。'}
          </p>
        ) : (
          <ul className="space-y-2">
            {visible.map((material) => (
              <MaterialRow
                key={material.id}
                material={material}
                onToggle={(enabled) => void setMaterialEnabled(material.id, enabled)}
                onRemove={() => {
                  if (window.confirm('删除这条资料？操作不可撤销。')) {
                    void removeMaterial(material.id);
                  }
                }}
              />
            ))}
          </ul>
        )}
      </div>
      <StageGateBar confirmLabel="确认文献调研，进入规划阶段" />
    </StageShell>
  );
});

function MaterialComposer({ onSubmit }: { onSubmit: (content: string) => Promise<void> }) {
  const [content, setContent] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async () => {
    if (!content.trim() || submitting) return;
    setSubmitting(true);
    try {
      await onSubmit(content);
      setContent('');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="border-b border-border bg-surface px-4 py-3">
      <textarea
        className="h-28 w-full resize-none rounded border border-border bg-bg p-2 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
        placeholder="粘贴文献摘要、笔记或资料正文..."
        value={content}
        onChange={(e) => setContent(e.target.value)}
      />
      <div className="mt-2 flex justify-end">
        <button
          className="rounded bg-primary px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={!content.trim() || submitting}
          onClick={() => void handleSubmit()}
        >
          {submitting ? '添加中...' : '添加'}
        </button>
      </div>
    </div>
  );
}

function MaterialRow({
  material,
  onToggle,
  onRemove,
}: {
  material: ProjectMaterial;
  onToggle: (enabled: boolean) => void;
  onRemove: () => void;
}) {
  const enabled = material.enabled ?? true;
  return (
    <li className="rounded border border-border bg-surface p-3">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate text-sm font-medium text-text">
              {materialTitle(material)}
            </span>
            <span className={`shrink-0 text-xs ${STATUS_CLASS[material.status]}`}>
              {STATUS_LABEL[material.status]}
            </span>
          </div>
          <p className="mt-1 text-xs text-text-muted">{materialSnippet(material)}</p>
          {material.errorMessage && (
            <p className="mt-1 text-xs text-error">{material.errorMessage}</p>
          )}
        </div>
        <label className="flex shrink-0 cursor-pointer items-center gap-1 text-xs text-text-muted">
          <input type="checkbox" checked={enabled} onChange={(e) => onToggle(e.target.checked)} />
          启用
        </label>
        <button
          className="shrink-0 rounded px-2 py-1 text-xs text-error hover:bg-error/5"
          onClick={onRemove}
        >
          删除
        </button>
      </div>
    </li>
  );
}
