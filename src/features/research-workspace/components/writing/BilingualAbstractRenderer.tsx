/**
 * 双语摘要只读渲染：中文摘要 + 英文摘要 + 各自关键词。
 * 供写作工作台 / 定稿阶段（BilingualAbstractPanel）与单环节工具页复用。
 */

import type { BilingualAbstractView } from '../../../../shared/api/researchWritingApi';

interface BilingualAbstractRendererProps {
  abstract: BilingualAbstractView;
}

export function BilingualAbstractRenderer({ abstract }: BilingualAbstractRendererProps) {
  const zh = abstract?.zh;
  const en = abstract?.en;
  if (!zh || !en) return null;
  const zhKeywords = zh.keywords ?? [];
  const enKeywords = en.keywords ?? [];
  return (
    <div className="flex flex-col gap-2">
      <div>
        <h4 className="text-xs font-medium text-text">中文摘要</h4>
        <p className="mt-1 whitespace-pre-wrap text-sm text-text">{zh.abstract}</p>
        {zhKeywords.length > 0 && (
          <p className="mt-1 text-xs text-text-muted">关键词：{zhKeywords.join('；')}</p>
        )}
      </div>
      <div>
        <h4 className="text-xs font-medium text-text">English Abstract</h4>
        <p className="mt-1 whitespace-pre-wrap text-sm text-text">{en.abstract}</p>
        {enKeywords.length > 0 && (
          <p className="mt-1 text-xs text-text-muted">Keywords: {enKeywords.join('; ')}</p>
        )}
      </div>
    </div>
  );
}
