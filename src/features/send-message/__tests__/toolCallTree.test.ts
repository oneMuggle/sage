/**
 * 委派工具卡 → 子代理活动树构建单测（P2-2，2026-12-12）。
 */
import { describe, expect, it } from 'vitest';

import type { SubagentLiveEvent, SubagentLiveState } from '../../../shared/api/types';
import {
  MAX_TREE_ACTIVITIES,
  MAX_TREE_CHILDREN,
  buildSubagentToolTree,
  findParentCycle,
} from '../toolCallTree';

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

function live(events: SubagentLiveEvent[]): SubagentLiveState {
  return { liveStep: null, waitingApproval: null, events };
}

describe('findParentCycle', () => {
  it('无环 / 外部引用 → null', () => {
    expect(findParentCycle({ a: 'ext', b: null })).toBeNull();
    expect(findParentCycle({ a: 'b', b: null })).toBeNull();
    expect(findParentCycle({})).toBeNull();
  });

  it('检测链环与自环（首尾相同）', () => {
    expect(findParentCycle({ a: 'b', b: 'a' })).toEqual(['a', 'b', 'a']);
    expect(findParentCycle({ a: 'a' })).toEqual(['a', 'a']);
  });
});

describe('buildSubagentToolTree', () => {
  it('只收 parent_tool_call_id 命中的任务，按事件 ts 升序', () => {
    const result = buildSubagentToolTree({
      parentToolCallId: 'call-1',
      live: {
        t1: live([evt('tool_call', { task_id: 't1', parent_tool_call_id: 'call-1', ts: 20 })]),
        t2: live([evt('tool_call', { task_id: 't2', parent_tool_call_id: 'call-1', ts: 10 })]),
        t3: live([evt('tool_call', { task_id: 't3', parent_tool_call_id: 'call-2', ts: 5 })]),
        t4: live([evt('tool_call', { task_id: 't4', ts: 1 })]),
      },
      plan: [
        { task_id: 't1', agent_id: 'writer', goal: '目标一' },
        { task_id: 't2', agent_id: 'coder', goal: '目标二' },
      ],
    });
    expect(result.omittedNodes).toBe(0);
    expect(result.nodes.map((node) => node.taskId)).toEqual(['t2', 't1']);
    expect(result.nodes[1]).toMatchObject({
      taskId: 't1',
      agentId: 'writer',
      goal: '目标一',
      phase: 'acting',
      live: true,
    });
  });

  it('plan 缺省时回落事件里的 agent/goal', () => {
    const result = buildSubagentToolTree({
      parentToolCallId: 'call-1',
      live: {
        t9: live([
          evt('tool_result', {
            task_id: 't9',
            agent_id: 'researcher',
            goal: '调研',
            parent_tool_call_id: 'call-1',
          }),
        ]),
      },
    });
    expect(result.nodes[0]).toMatchObject({
      agentId: 'researcher',
      goal: '调研',
      phase: 'observing',
    });
  });

  it('子任务上限：取最新 maxChildren 个并记 omittedNodes', () => {
    const entries: Record<string, SubagentLiveState> = {};
    for (let index = 0; index < 9; index += 1) {
      entries[`t${index}`] = live([
        evt('tool_call', { task_id: `t${index}`, parent_tool_call_id: 'call-1', ts: index }),
      ]);
    }
    const result = buildSubagentToolTree({ parentToolCallId: 'call-1', live: entries });
    expect(result.nodes).toHaveLength(MAX_TREE_CHILDREN);
    expect(result.omittedNodes).toBe(1);
    expect(result.nodes[0].taskId).toBe('t1'); // 最新 8 个：t1..t8
    expect(result.nodes[result.nodes.length - 1].taskId).toBe('t8');
  });

  it('活动上限：尾部保留并记 omittedActivities', () => {
    const result = buildSubagentToolTree({
      parentToolCallId: 'call-1',
      live: {
        t1: live([
          evt('tool_call', {
            task_id: 't1',
            parent_tool_call_id: 'call-1',
            tool_name: 'a',
            tool_call_id: 'c1',
            ts: 1,
          }),
          evt('tool_call', {
            task_id: 't1',
            parent_tool_call_id: 'call-1',
            tool_name: 'b',
            tool_call_id: 'c2',
            ts: 2,
          }),
          evt('tool_call', {
            task_id: 't1',
            parent_tool_call_id: 'call-1',
            tool_name: 'c',
            tool_call_id: 'c3',
            ts: 3,
          }),
        ]),
      },
      maxActivities: 2,
    });
    expect(result.nodes[0].activities.map((item) => item.title)).toEqual(['b', 'c']);
    expect(result.nodes[0].omittedActivities).toBe(1);
  });

  it('空输入 / 无命中 → 空树', () => {
    expect(buildSubagentToolTree({ parentToolCallId: null, live: {} })).toEqual({
      nodes: [],
      omittedNodes: 0,
    });
    expect(
      buildSubagentToolTree({
        parentToolCallId: 'call-x',
        live: { t1: live([evt('tool_call', { parent_tool_call_id: 'other' })]) },
      }),
    ).toEqual({ nodes: [], omittedNodes: 0 });
    expect(buildSubagentToolTree({ parentToolCallId: 'call-1', live: { t1: live([]) } })).toEqual({
      nodes: [],
      omittedNodes: 0,
    });
  });
});

describe('评审回归：回落与默认上限（P2-2）', () => {
  it('plan/首事件缺省时回落取命中事件的 agent/goal', () => {
    const result = buildSubagentToolTree({
      parentToolCallId: 'call-1',
      live: {
        t1: live([
          evt('failed', { task_id: 't1', agent_id: '', goal: '', ts: 1 }),
          evt('tool_call', {
            task_id: 't1',
            agent_id: 'coder',
            goal: '命中目标',
            parent_tool_call_id: 'call-1',
            ts: 2,
          }),
        ]),
      },
    });
    expect(result.nodes[0]).toMatchObject({ agentId: 'coder', goal: '命中目标' });
  });

  it('默认活动上限为 10（超出记省略）', () => {
    const events = Array.from({ length: 12 }, (_, index) =>
      evt('tool_call', {
        task_id: 't1',
        parent_tool_call_id: 'call-1',
        tool_name: `tool${index}`,
        tool_call_id: `c${index}`,
        ts: index,
      }),
    );
    const result = buildSubagentToolTree({
      parentToolCallId: 'call-1',
      live: { t1: live(events) },
    });
    expect(result.nodes[0].activities).toHaveLength(MAX_TREE_ACTIVITIES);
    expect(result.nodes[0].omittedActivities).toBe(2);
  });
});
