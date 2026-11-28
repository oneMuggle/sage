import { describe, expect, it } from 'vitest';

import { LEGACY_AGENT_PARTITION, agentPartitionFor } from '../sessionPartition';

describe('agentPartitionFor', () => {
  it('falls back to the legacy shared partition when no conversation is given', () => {
    expect(agentPartitionFor()).toBe(LEGACY_AGENT_PARTITION);
    expect(agentPartitionFor(null)).toBe(LEGACY_AGENT_PARTITION);
    expect(agentPartitionFor('')).toBe(LEGACY_AGENT_PARTITION);
    expect(agentPartitionFor('   ')).toBe(LEGACY_AGENT_PARTITION);
  });

  it('derives a per-conversation partition from a regular id', () => {
    expect(agentPartitionFor('conv-20261128-abcd')).toBe(
      'persist:sage-agent-conv-20261128-abcd',
    );
    expect(agentPartitionFor('  0123456789abcdef ')).toBe(
      'persist:sage-agent-0123456789abcdef',
    );
  });

  it('is stable per conversation and isolated across conversations', () => {
    const a = agentPartitionFor('conv-aaaaaaaaaaaa');
    const b = agentPartitionFor('conv-bbbbbbbbbbbb');
    expect(agentPartitionFor('conv-aaaaaaaaaaaa')).toBe(a);
    expect(a).not.toBe(b);
    expect(a).not.toBe(LEGACY_AGENT_PARTITION);
  });

  it('hashes irregular ids so path separators never leak into the partition', () => {
    const partition = agentPartitionFor('../../evil/conv id');
    expect(partition).toMatch(/^persist:sage-agent-[0-9a-f]{16}$/);
    expect(partition).not.toContain('/');
    expect(agentPartitionFor('../../evil/conv id')).toBe(partition);
  });

  it('hashes too-short ids to avoid collisions with reserved names', () => {
    expect(agentPartitionFor('abc')).toMatch(/^persist:sage-agent-[0-9a-f]{16}$/);
  });
});
