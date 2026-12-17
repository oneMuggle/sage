/**
 * 双语摘要面板（会话级）：从已汇编草稿独立生成中英文摘要 + 关键词。
 * 生成结果随写作会话持久化，刷新后可回显。
 */

import type { BilingualAbstractView } from '../../../../shared/api/researchWritingApi';

import { BilingualAbstractRenderer } from './BilingualAbstractRenderer';

interface BilingualAbstractPanelProps {
  abstract: BilingualAbstractView | null | undefined;
  busy: boolean;
  disabled?: boolean;
  onGenerate: () => void;
}

export function BilingualAbstractPanel({
  abstract,
  busy,
  disabled,
  onGenerate,
}: BilingualAbstractPanelProps) {
  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="flex items-center gap-2">
        <span className="text-xs font-medium text-text">双语摘要</span>
        <button
          type="button"
          className="ml-auto rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={onGenerate}
          disabled={busy || disabled}
        >
          {busy ? '生成中...' : abstract ? '重新生成' : '生成双语摘要'}
        </button>
      </div>
      {abstract ? (
        <div className="mt-2">
          <BilingualAbstractRenderer abstract={abstract} />
        </div>
      ) : (
        <p className="mt-1 text-xs text-text-muted">
          中英文两版独立撰写（非逐字翻译）+ 关键词，摘要不含引用。
        </p>
      )}
    </div>
  );
}
