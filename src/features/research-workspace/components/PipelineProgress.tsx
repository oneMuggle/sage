/**
 * 流水线阶段过渡覆盖层：推进/刷新状态期间遮罩内容区。
 */

import { Loader2 } from 'lucide-react';

export function PipelineProgress({ label = '正在同步流水线...' }: { label?: string }) {
  return (
    <div className="absolute inset-0 z-10 flex items-center justify-center bg-bg/60 backdrop-blur-[1px]">
      <div className="flex items-center gap-2 rounded border border-border bg-surface px-4 py-2 text-sm text-text shadow-sm">
        <Loader2 size={16} className="animate-spin text-primary" />
        {label}
      </div>
    </div>
  );
}
