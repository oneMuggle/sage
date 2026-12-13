/**
 * 预检阶段：投稿前完整性自检（7 模式）。未通过时推进回「论文写作」。
 */

import { memo } from 'react';

import { IntegrityCheckPanel } from '../components/IntegrityCheckPanel';

export const PreIntegrityStage = memo(function PreIntegrityStage() {
  return (
    <IntegrityCheckPanel
      stage="pre_integrity"
      title="完整性自检"
      description="投稿前检查 7 种 AI 科研失败模式；未通过时可继续推进回到写作阶段。"
      nextLabel="进入模拟审稿"
    />
  );
});
