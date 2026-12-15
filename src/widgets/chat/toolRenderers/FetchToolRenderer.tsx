/**
 * FetchToolRenderer — 专用 web_fetch / http_download 工具卡片（P2-P）。
 *
 * 显示: verb + host（标题）+ 完整 URL（正文）+ 证据预览。
 */

import { Download, Globe } from 'lucide-react';

import type { ToolCall } from '../../../shared/lib/store';

import { ToolCallCard } from './ToolCallCard';
import { ToolEvidencePreview } from './ToolEvidencePreview';
import { useToolStatus } from './toolStatus';

function hostOf(url: string): string {
  if (!url) return '';
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

export function FetchToolRenderer({ tc }: { tc: ToolCall }) {
  const status = useToolStatus(tc);
  const isDownload = tc.name === 'http_download';
  const url = String(tc.args.url ?? '');
  const host = hostOf(url);
  const Icon = isDownload ? Download : Globe;
  const verb = isDownload ? 'Download' : 'Fetch';

  return (
    <ToolCallCard
      tc={tc}
      toolName={tc.name}
      title={
        <span className="flex items-center gap-1.5">
          <Icon className="w-3.5 h-3.5 text-primary shrink-0" />
          <span className="font-medium">{verb}</span>
          {host ? (
            <span className="text-text truncate max-w-[200px]" title={url}>
              {host}
            </span>
          ) : null}
        </span>
      }
      summary={<span className="text-ui-xs" />}
      defaultCollapsed
    >
      <div className="font-mono text-ui-2xs text-text-secondary py-0.5 break-all">{url}</div>
      <ToolEvidencePreview tc={tc} status={status} />
    </ToolCallCard>
  );
}
