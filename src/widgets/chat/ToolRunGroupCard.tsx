/**
 * ToolRunGroupCard — 同类连续工具调用的父组卡（2026-12-14，UI 优化 P0-5）。
 *
 * 折叠态显示「类别 · 数量 + 状态 + 最新一条摘要」；运行中默认展开、
 * 全部完成时自动收起（ZCode 行为）。子项渲染复用 Message 的 renderOne。
 */
import {
  Ban,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Loader2,
  Pencil,
  Search,
  Terminal,
  XCircle,
} from 'lucide-react';
import type { ComponentType, ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';

import { humanizeToolCall } from '../../shared/lib/humanize';
import { useI18n, type TranslationKey } from '../../shared/lib/i18n';
import type { ToolCall } from '../../shared/lib/store';

import type { ToolCallCategory, ToolCallRunItem, ToolRunStatus } from './toolCallGrouping';

const CATEGORY_META: Record<
  ToolCallCategory,
  { Icon: ComponentType<{ className?: string }>; labelKey: TranslationKey }
> = {
  explore: { Icon: Search, labelKey: 'chat.toolGroup.explore' },
  execute: { Icon: Terminal, labelKey: 'chat.toolGroup.execute' },
  changes: { Icon: Pencil, labelKey: 'chat.toolGroup.changes' },
};

const STATUS_META: Record<
  ToolRunStatus,
  {
    Icon: ComponentType<{ className?: string; 'aria-label'?: string }>;
    labelKey: TranslationKey;
    cls: string;
  }
> = {
  running: {
    Icon: Loader2,
    labelKey: 'chat.toolGroup.status.running',
    cls: 'text-info animate-spin',
  },
  error: { Icon: XCircle, labelKey: 'chat.toolGroup.status.error', cls: 'text-error' },
  aborted: { Icon: Ban, labelKey: 'chat.toolGroup.status.aborted', cls: 'text-muted' },
  success: { Icon: CheckCircle2, labelKey: 'chat.toolGroup.status.success', cls: 'text-success' },
};

export interface ToolRunGroupCardProps {
  category: ToolCallCategory;
  items: readonly ToolCallRunItem[];
  status: ToolRunStatus;
  renderItem: (tc: ToolCall, idx: number) => ReactNode;
  /** 外部强制默认展开（如外层 ToolGroupToggle 已处于展开态） */
  defaultExpanded?: boolean;
}

export function ToolRunGroupCard({
  category,
  items,
  status,
  renderItem,
  defaultExpanded,
}: ToolRunGroupCardProps) {
  const { t } = useI18n();
  const isRunning = status === 'running';
  const [expanded, setExpanded] = useState(defaultExpanded ?? isRunning);
  const prevRunning = useRef(isRunning);
  useEffect(() => {
    if (prevRunning.current && !isRunning) setExpanded(false);
    prevRunning.current = isRunning;
  }, [isRunning]);

  const { Icon: CategoryIcon, labelKey } = CATEGORY_META[category];
  const { Icon: StatusIcon, labelKey: statusKey, cls: statusCls } = STATUS_META[status];
  const latest = items[items.length - 1];
  const latestHuman = latest ? humanizeToolCall(latest.tc.name, latest.tc.args) : null;
  const latestSummary = latestHuman ? `${latestHuman.verb} ${latestHuman.object}`.trim() : '';

  return (
    <div
      data-testid="tool-run-group"
      data-category={category}
      className="rounded border border-border bg-bg-subtle text-ui-sm"
    >
      <button
        type="button"
        data-testid="tool-run-group-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center gap-1.5 px-2 py-1.5 text-left hover:bg-bg-hover transition-colors"
      >
        {expanded ? (
          <ChevronDown className="w-3 h-3 text-text-muted shrink-0" aria-hidden="true" />
        ) : (
          <ChevronRight className="w-3 h-3 text-text-muted shrink-0" aria-hidden="true" />
        )}
        <CategoryIcon className="w-3 h-3 text-primary shrink-0" />
        <span className="font-medium text-text">{t(labelKey)}</span>
        <span className="tabular-nums text-ui-xs text-text-muted">{items.length}</span>
        <StatusIcon className={`w-3 h-3 shrink-0 ${statusCls}`} aria-label={t(statusKey)} />
        {!expanded && latestSummary && (
          <span className="ml-auto truncate text-ui-2xs text-muted" title={latestSummary}>
            {latestSummary}
          </span>
        )}
      </button>
      {expanded && (
        <div className="flex flex-col gap-1.5 border-t border-border/50 p-1.5">
          {items.map(({ tc, idx }) => renderItem(tc, idx))}
        </div>
      )}
    </div>
  );
}
