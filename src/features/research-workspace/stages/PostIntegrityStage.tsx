/**
 * 终检阶段：定稿前完整性复检（7 模式）。未通过时推进回「修订教练」。
 */

import { memo } from 'react';

import { IntegrityCheckPanel } from '../components/IntegrityCheckPanel';

export const PostIntegrityStage = memo(function PostIntegrityStage() {
  return (
    <IntegrityCheckPanel
      stage="post_integrity"
      title="终检"
      description="定稿前复检 7 种 AI 科研失败模式；未通过时可继续推进回到修订阶段。"
      nextLabel="进入定稿导出"
    />
  );
});
