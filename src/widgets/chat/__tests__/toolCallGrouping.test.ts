import { describe, expect, it } from 'vitest';

import type { ToolCall } from '../../../shared/lib/store';
import {
  buildToolCallRuns,
  classifyToolCallCategory,
  isUngroupableToolCall,
  summarizeRunStatus,
} from '../toolCallGrouping';

const tc = (name: string, extra: Partial<ToolCall> = {}): ToolCall => ({
  name,
  args: {},
  result: 'ok',
  ...extra,
});

describe('classifyToolCallCategory', () => {
  it('maps known tool names to categories', () => {
    expect(classifyToolCallCategory('read_file')).toBe('explore');
    expect(classifyToolCallCategory('grep_search')).toBe('explore');
    expect(classifyToolCallCategory('bash')).toBe('execute');
    expect(classifyToolCallCategory('write_file')).toBe('changes');
    expect(classifyToolCallCategory('edit_file')).toBe('changes');
  });
  it('returns null for unclassified tools', () => {
    expect(classifyToolCallCategory('web_search')).toBeNull();
    expect(classifyToolCallCategory('mcp__github__list_prs')).toBeNull();
  });
});

describe('isUngroupableToolCall', () => {
  it('marks special calls as ungroupable', () => {
    expect(isUngroupableToolCall(tc('bash', { metadata: { blockReason: 'antibot_cf' } }))).toBe(
      true,
    );
    expect(
      isUngroupableToolCall(tc('bash', { metadata: { imageData: 'data:image/png;base64,x' } })),
    ).toBe(true);
    expect(isUngroupableToolCall(tc('agent'))).toBe(true);
    expect(isUngroupableToolCall(tc('dispatch_subagents'))).toBe(true);
    expect(
      isUngroupableToolCall(tc('bash', { metadata: { richMedia: [{ url: '/api/x' } as never] } })),
    ).toBe(true);
    expect(isUngroupableToolCall(tc('read_file', { id: 't1' }), { t1: [{ id: 'a1' } as never] })).toBe(
      true,
    );
    expect(isUngroupableToolCall(tc('read_file'))).toBe(false);
  });
});

describe('buildToolCallRuns', () => {
  it('groups contiguous same-category calls and keeps singles otherwise', () => {
    const runs = buildToolCallRuns([
      tc('bash'),
      tc('bash'),
      tc('web_search'),
      tc('read_file'),
      tc('write_file'),
      tc('edit_file'),
    ]);
    expect(runs.map((r) => r.kind)).toEqual(['group', 'single', 'single', 'group']);
    expect(runs[0]).toMatchObject({ kind: 'group', category: 'execute' });
    expect(runs[3]).toMatchObject({ kind: 'group', category: 'changes' });
    if (runs[0].kind === 'group') {
      expect(runs[0].items.map((i) => i.idx)).toEqual([0, 1]);
      expect(runs[0].key).toBe('group-0-execute');
    }
  });

  it('breaks a run at an ungroupable special call', () => {
    const runs = buildToolCallRuns([
      tc('write_file'),
      tc('edit_file', { metadata: { blockReason: 'x' } }),
      tc('write_file'),
      tc('edit_file'),
    ]);
    expect(runs.map((r) => r.kind)).toEqual(['single', 'single', 'group']);
  });

  it('keeps a lone call as single', () => {
    const runs = buildToolCallRuns([tc('bash'), tc('web_search')]);
    expect(runs.every((r) => r.kind === 'single')).toBe(true);
    expect(runs.map((r) => r.key)).toEqual(['single-0', 'single-1']);
  });
});

describe('summarizeRunStatus', () => {
  const items = (calls: ToolCall[]) => calls.map((t, idx) => ({ tc: t, idx }));
  it('running wins, then error, then aborted, then success', () => {
    expect(summarizeRunStatus(items([tc('bash', { result: undefined })]))).toBe('running');
    expect(
      summarizeRunStatus(
        items([tc('bash'), tc('bash', { result: 'exit_code: 1', metadata: { isError: true } })]),
      ),
    ).toBe('error');
    expect(summarizeRunStatus(items([tc('bash', { metadata: { aborted: true } })]))).toBe(
      'aborted',
    );
    expect(summarizeRunStatus(items([tc('bash')]))).toBe('success');
  });
});
