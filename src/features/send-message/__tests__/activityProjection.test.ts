/**
 * 子代理活动中央投影单测（P2-1，2026-12-12）。
 */
import { describe, expect, it } from 'vitest';

import type { SubagentLiveEvent } from '../../../shared/api/types';
import {
  MAX_ACTIVITY_DETAIL_CHARS,
  MAX_ACTIVITY_ITEMS,
  deriveTurnPhase,
  isActivityLive,
  projectAgentActivity,
  projectLiveActivity,
} from '../activityProjection';

function evt(
  phase: SubagentLiveEvent['phase'],
  overrides: Partial<SubagentLiveEvent> = {},
): SubagentLiveEvent {
  return {
    state: 'subagent_event',
    run_id: 'r1',
    task_id: 't1',
    agent_id: 'coder',
    goal: 'g',
    phase,
    ts: 1000,
    ...overrides,
  };
}

describe('projectAgentActivity — 工具配对', () => {
  it('tool_call + tool_result 配对为单条完成态（含耗时与结果摘要）', () => {
    const items = projectAgentActivity([
      evt('tool_call', { tool_name: 'read_file', args_summary: 'src/a.ts', tool_call_id: 'c1' }),
      evt('tool_result', {
        tool_name: 'read_file',
        preview: '文件内容',
        tool_call_id: 'c1',
        duration_ms: 120,
      }),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      id: 'c1',
      kind: 'tool',
      status: 'completed',
      title: 'read_file',
      detail: '文件内容',
      durationMs: 120,
      isError: false,
      agentId: 'coder',
      taskId: 't1',
    });
  });

  it('is_error 结果 → error 状态', () => {
    const items = projectAgentActivity([
      evt('tool_call', { tool_name: 'bash', tool_call_id: 'c2' }),
      evt('tool_result', { tool_name: 'bash', tool_call_id: 'c2', is_error: true }),
    ]);
    expect(items[0].status).toBe('error');
    expect(items[0].isError).toBe(true);
  });

  it('环形缓冲截断后孤立结果独立成条（不丢信息）', () => {
    const items = projectAgentActivity([
      evt('tool_result', {
        tool_name: 'read_file',
        preview: '孤立结果',
        tool_call_id: 'c-gone',
        duration_ms: 9,
      }),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      id: 'c-gone',
      status: 'completed',
      detail: '孤立结果',
      durationMs: 9,
    });
  });

  it('缺 tool_call_id 的旧事件走合成 id 且结果不误配', () => {
    const items = projectAgentActivity([
      evt('tool_call', { tool_name: 'a', ts: 1 }),
      evt('tool_result', { tool_name: 'a', preview: 'r', ts: 2 }),
    ]);
    expect(items).toHaveLength(2);
    expect(items[0].status).toBe('running');
    expect(items[1].status).toBe('completed');
    expect(items[0].id).not.toBe(items[1].id);
  });

  it('多条调用保序', () => {
    const items = projectAgentActivity([
      evt('tool_call', { tool_name: 'a', tool_call_id: 'c1' }),
      evt('tool_call', { tool_name: 'b', tool_call_id: 'c2' }),
      evt('tool_result', { tool_name: 'a', tool_call_id: 'c1' }),
      evt('tool_result', { tool_name: 'b', tool_call_id: 'c2', is_error: true }),
    ]);
    expect(items.map((item) => item.title)).toEqual(['a', 'b']);
    expect(items.map((item) => item.status)).toEqual(['completed', 'error']);
  });
});

describe('projectAgentActivity — 审批/提问/失败/预算', () => {
  it('审批请求 → 等待；通过 → completed', () => {
    const items = projectAgentActivity([
      evt('approval_requested', { tool_name: 'write_file' }),
      evt('approval_resolved', { approved: true }),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      kind: 'approval',
      status: 'completed',
      detail: '审批通过',
    });
  });

  it('审批被拒绝 → error', () => {
    const items = projectAgentActivity([
      evt('approval_requested', { tool_name: 'bash' }),
      evt('approval_resolved', { approved: false }),
    ]);
    expect(items[0].status).toBe('error');
    expect(items[0].detail).toBe('审批被拒绝');
  });

  it('提问 → 等待用户回答', () => {
    const items = projectAgentActivity([evt('question', { live_step: '请选择方案' })]);
    expect(items[0]).toMatchObject({
      kind: 'question',
      status: 'waiting',
      detail: '请选择方案',
    });
  });

  it('失败与预算延长成条', () => {
    const items = projectAgentActivity([
      evt('failed', { preview: 'boom' }),
      evt('budget_extended', { live_step: '预算已延长到 20 步' }),
    ]);
    expect(items[0]).toMatchObject({ kind: 'failed', status: 'error', detail: 'boom' });
    expect(items[1]).toMatchObject({ kind: 'budget', status: 'info' });
  });

  it('detail 单行折叠 + 截断', () => {
    const longText = `a\n\nb   ${'c'.repeat(300)}`;
    const items = projectAgentActivity([
      evt('tool_call', { tool_name: 'x', args_summary: longText, tool_call_id: 'c1' }),
    ]);
    expect(items[0].detail ?? '').not.toContain('\n');
    expect((items[0].detail ?? '').length).toBe(MAX_ACTIVITY_DETAIL_CHARS);
    expect(items[0].detail?.endsWith('…')).toBe(true);
  });

  it('条目上限 MAX_ACTIVITY_ITEMS（尾部保留）', () => {
    const events = Array.from({ length: MAX_ACTIVITY_ITEMS + 5 }, (_, index) =>
      evt('tool_call', { tool_name: `t${index}`, tool_call_id: `c${index}` }),
    );
    const items = projectAgentActivity(events);
    expect(items).toHaveLength(MAX_ACTIVITY_ITEMS);
    expect(items[items.length - 1].title).toBe(`t${MAX_ACTIVITY_ITEMS + 4}`);
  });
});

describe('deriveTurnPhase / isActivityLive', () => {
  it('空事件 → idle 且不算 live', () => {
    expect(deriveTurnPhase([])).toBe('idle');
    expect(deriveTurnPhase(null)).toBe('idle');
    expect(isActivityLive('idle')).toBe(false);
  });

  it('相位矩阵', () => {
    expect(deriveTurnPhase([evt('tool_call')])).toBe('acting');
    expect(deriveTurnPhase([evt('tool_result')])).toBe('observing');
    expect(deriveTurnPhase([evt('approval_requested')])).toBe('waiting');
    expect(deriveTurnPhase([evt('question')])).toBe('waiting');
    expect(deriveTurnPhase([evt('failed')])).toBe('failed');
    expect(deriveTurnPhase([evt('approval_resolved')])).toBe('observing');
  });

  it('以最近可定相事件为准；budget_extended 不改变相位', () => {
    expect(deriveTurnPhase([evt('tool_call'), evt('tool_result'), evt('budget_extended')])).toBe(
      'observing',
    );
    expect(deriveTurnPhase([evt('approval_requested'), evt('approval_resolved')])).toBe(
      'observing',
    );
  });

  it('被拒绝的 approval_resolved → waiting（拒绝后并未恢复执行）', () => {
    expect(
      deriveTurnPhase([evt('approval_requested'), evt('approval_resolved', { approved: false })]),
    ).toBe('waiting');
    expect(isActivityLive('waiting')).toBe(false);
  });

  it('failed 不粘滞：其后出现恢复活动按恢复执行处理（语义锁定）', () => {
    expect(deriveTurnPhase([evt('failed'), evt('tool_result')])).toBe('observing');
  });

  it('只有 acting / observing 算 live（failed / waiting 不算）', () => {
    expect(isActivityLive('acting')).toBe(true);
    expect(isActivityLive('observing')).toBe(true);
    expect(isActivityLive('waiting')).toBe(false);
    expect(isActivityLive('failed')).toBe(false);
    expect(isActivityLive('idle')).toBe(false);
  });
});

describe('projectLiveActivity', () => {
  it('汇总 items/phase/live', () => {
    const summary = projectLiveActivity({
      liveStep: '🔧 read_file src/a.ts',
      waitingApproval: null,
      events: [evt('tool_call', { tool_name: 'read_file', tool_call_id: 'c1' })],
    });
    expect(summary.items).toHaveLength(1);
    expect(summary.phase).toBe('acting');
    expect(summary.live).toBe(true);
  });

  it('无事件时 idle 且不算 live', () => {
    const summary = projectLiveActivity({
      liveStep: '读代码',
      waitingApproval: null,
      events: [],
    });
    expect(summary.items).toEqual([]);
    expect(summary.phase).toBe('idle');
    expect(summary.live).toBe(false);
  });
});

describe('评审回归：边界语义（P2-1）', () => {
  it('重复 tool_call_id 复用同一条目（不出现永久 running）', () => {
    const items = projectAgentActivity([
      evt('tool_call', { tool_name: 'a', tool_call_id: 'dup', ts: 1 }),
      evt('tool_call', { tool_name: 'a', tool_call_id: 'dup', ts: 2 }),
      evt('tool_result', { tool_name: 'a', tool_call_id: 'dup', ts: 3 }),
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].status).toBe('completed');
  });

  it('孤立 approval_resolved（无前置请求）不产生条目也不抛错', () => {
    const items = projectAgentActivity([evt('approval_resolved', { approved: true })]);
    expect(items).toEqual([]);
  });

  it('多条审批请求 + 逐次 resolve：后进先出配对', () => {
    const items = projectAgentActivity([
      evt('approval_requested', { tool_name: 'A', ts: 1 }),
      evt('approval_requested', { tool_name: 'B', ts: 2 }),
      evt('approval_resolved', { approved: true, ts: 3 }),
      evt('approval_resolved', { approved: false, ts: 4 }),
    ]);
    expect(items).toHaveLength(2);
    expect(items.map((item) => item.status)).toEqual(['error', 'completed']);
  });

  it('>20 条事件：尾部进行中的 tool_call 不被裁', () => {
    const events = [
      ...Array.from({ length: 25 }, (_, index) =>
        evt('tool_call', { tool_name: `old${index}`, tool_call_id: `c${index}` }),
      ),
      evt('tool_call', { tool_name: 'tail', tool_call_id: 'tail' }),
    ];
    const items = projectAgentActivity(events);
    expect(items).toHaveLength(MAX_ACTIVITY_ITEMS);
    expect(items[items.length - 1].title).toBe('tail');
    expect(items[items.length - 1].status).toBe('running');
  });
});
