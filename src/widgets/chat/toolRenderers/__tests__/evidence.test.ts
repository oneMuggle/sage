// src/widgets/chat/toolRenderers/__tests__/evidence.test.ts
//
// 2026-12-06 工具卡展示重构 M1：按 tool family 的证据摘要纯函数。
import { describe, expect, it } from 'vitest';

import type { ToolCall } from '../../../../shared/lib/store';
import { buildToolEvidence } from '../evidence';

const TEN_LINES = Array.from({ length: 10 }, (_, i) => `line-${i + 1}`).join('\n');

function makeTc(overrides: Partial<ToolCall>): ToolCall {
  return { name: 'bash', args: {}, ...overrides };
}

describe('shell evidence', () => {
  it('running keeps the tail 8 lines', () => {
    const tc = makeTc({ result: JSON.stringify({ exit_code: 0, stdout: TEN_LINES }) });
    const evidence = buildToolEvidence(tc, 'running');
    expect(evidence.family).toBe('shell');
    expect(evidence.lines.map((l) => l.text)).toEqual([
      'line-3',
      'line-4',
      'line-5',
      'line-6',
      'line-7',
      'line-8',
      'line-9',
      'line-10',
    ]);
    expect(evidence.omittedLines).toBe(2);
    expect(evidence.badge).toBe('exit 0');
  });

  it('failed prefers stderr tail 6', () => {
    const tc = makeTc({
      result: JSON.stringify({
        exit_code: 2,
        stdout: 'ignored',
        stderr: TEN_LINES,
      }),
    });
    const evidence = buildToolEvidence(tc, 'error');
    expect(evidence.exitCode).toBe(2);
    expect(evidence.badge).toBe('exit 2');
    expect(evidence.lines).toHaveLength(6);
    expect(evidence.lines[0].kind).toBe('stderr');
    expect(evidence.lines[0].text).toBe('line-5');
  });

  it('success shows head 3 + tail 3 with omitted count', () => {
    const tc = makeTc({ result: JSON.stringify({ exit_code: 0, stdout: TEN_LINES }) });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.lines.map((l) => l.text)).toEqual([
      'line-1',
      'line-2',
      'line-3',
      'line-8',
      'line-9',
      'line-10',
    ]);
    expect(evidence.omittedLines).toBe(4);
  });

  it('surfaces the structured truncated flag', () => {
    const tc = makeTc({
      result: JSON.stringify({ exit_code: 0, stdout: 'out', truncated: true }),
    });
    expect(buildToolEvidence(tc, 'success').truncated).toBe(true);
  });
});

describe('read evidence', () => {
  it('exposes total lines badge, content head and truncation', () => {
    const tc = makeTc({
      name: 'read_file',
      args: { path: 'src/x.ts' },
      result: JSON.stringify({
        total_lines: 6,
        content: 'a\nb\nc\nd\ne\nf',
        truncated: true,
      }),
    });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.family).toBe('read');
    expect(evidence.badge).toBe('6 行');
    expect(evidence.lines.map((l) => l.text)).toEqual(['a', 'b', 'c', 'd']);
    expect(evidence.omittedLines).toBe(2);
    expect(evidence.truncated).toBe(true);
  });

  it('falls back to generic when the result is not structured', () => {
    const tc = makeTc({ name: 'read_file', result: 'plain content' });
    expect(buildToolEvidence(tc, 'success').family).toBe('generic');
  });
});

describe('search evidence', () => {
  it('counts structured results arrays', () => {
    const tc = makeTc({
      name: 'codebase_search',
      args: { query: 'auth' },
      result: JSON.stringify({ query: 'auth', results: [1, 2, 3, 4, 5] }),
    });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.family).toBe('search');
    expect(evidence.badge).toBe('5 条结果');
  });

  it('falls back to "N results" text parsing', () => {
    const tc = makeTc({ name: 'web_search', result: 'Found 7 results for query' });
    expect(buildToolEvidence(tc, 'success').badge).toBe('7 条结果');
  });
});

describe('edit evidence', () => {
  it('renders -old/+new diff lines for edit_file', () => {
    const tc = makeTc({
      name: 'edit_file',
      args: { file_path: 'src/x.ts', old_string: 'const a = 1;', new_string: 'const a = 2;' },
      result: '{"success":true}',
    });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.family).toBe('edit');
    expect(evidence.badge).toBe('+1 −1');
    expect(evidence.lines).toEqual([
      { text: '- const a = 1;', kind: 'remove' },
      { text: '+ const a = 2;', kind: 'add' },
    ]);
  });

  it('shows content line count for write_file', () => {
    const tc = makeTc({
      name: 'write_file',
      args: { path: 'src/new.ts', content: '1\n2\n3\n4\n5' },
      result: '{"success":true}',
    });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.badge).toBe('5 行');
    expect(evidence.lines).toHaveLength(3);
    expect(evidence.omittedLines).toBe(2);
  });
});

describe('generic evidence', () => {
  it('keeps head 3 + tail 3 of plain results', () => {
    const tc = makeTc({ name: 'mystery_tool', result: TEN_LINES });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.family).toBe('generic');
    expect(evidence.lines).toHaveLength(6);
    expect(evidence.omittedLines).toBe(4);
    expect(evidence.lines[0].text).toBe('line-1');
    expect(evidence.lines[5].text).toBe('line-10');
  });
});

describe('regression boundaries', () => {
  it('search preview never duplicates lines when tail=0', () => {
    const tc = makeTc({ name: 'codebase_search', result: 'a\nb\nc\nd\ne' });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.lines.map((l) => l.text)).toEqual(['a', 'b', 'c']);
    expect(evidence.omittedLines).toBe(2);
  });

  it('shell structured empty output never falls back to raw JSON', () => {
    const tc = makeTc({ result: JSON.stringify({ exit_code: 0, stdout: '', stderr: '' }) });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.lines).toEqual([]);
  });

  it('trailing newline does not inflate the omitted count', () => {
    const tc = makeTc({ name: 'mystery_tool', result: 'a\nb\nc\n' });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.omittedLines).toBe(0);
    expect(evidence.lines.map((l) => l.text)).toEqual(['a', 'b', 'c']);
  });

  it('edit badge reports real line counts, not preview-clipped counts', () => {
    const longOld = Array.from({ length: 9 }, (_, i) => `old-${i + 1}`).join('\n');
    const longNew = Array.from({ length: 8 }, (_, i) => `new-${i + 1}`).join('\n');
    const tc = makeTc({
      name: 'edit_file',
      args: { file_path: 'x', old_string: longOld, new_string: longNew },
    });
    const evidence = buildToolEvidence(tc, 'success');
    expect(evidence.badge).toBe('+8 −9');
    expect(evidence.lines).toHaveLength(12); // 6 remove + 6 add
    expect(evidence.omittedLines).toBe(3 + 2);
  });
});
