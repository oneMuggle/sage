/**
 * 内嵌浏览器分区名解析（P2-2）：按对话派生持久分区。
 *
 * - 有对话 id → `persist:sage-agent-<id>`：cookie/localStorage 按对话隔离；
 * - 无归属（渲染池、旧调用方）→ 旧共享分区 `persist:sage-agent-browser`，
 *   保持既有行为；
 * - 非常规 id（含路径分隔等）→ sha1 摘要，避免分区名注入与碰撞。
 */

import { createHash } from 'node:crypto';

export const LEGACY_AGENT_PARTITION = 'persist:sage-agent-browser';

const PARTITION_PREFIX = 'persist:sage-agent-';
const SAFE_ID_RE = /^[A-Za-z0-9_-]{8,48}$/;

export function agentPartitionFor(conversation?: string | null): string {
  const raw = (conversation ?? '').trim();
  if (!raw) return LEGACY_AGENT_PARTITION;
  if (SAFE_ID_RE.test(raw)) return PARTITION_PREFIX + raw;
  const digest = createHash('sha1').update(raw).digest('hex').slice(0, 16);
  return PARTITION_PREFIX + digest;
}
