/**
 * 阶段通用壳：标题栏 + 动作区 + 内容区。
 *
 * 9 个阶段视图共用同一套外壳，保证阶段切换时头部结构一致。
 */

import type { ReactNode } from 'react';

interface StageShellProps {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
}

export function StageShell({ title, description, actions, children }: StageShellProps) {
  return (
    <div className="flex h-full flex-col">
      <header className="flex items-start gap-3 border-b border-border bg-surface px-4 py-2.5">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">{title}</h2>
          {description ? <p className="mt-0.5 text-xs text-text-muted">{description}</p> : null}
        </div>
        {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
      </header>
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </div>
  );
}
