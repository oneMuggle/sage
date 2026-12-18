import { beforeEach, describe, expect, it } from 'vitest';

import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';

describe('chatStreamStore · planProgress', () => {
  beforeEach(() => {
    useChatStreamStore.setState({ sessions: {} });
  });

  it('setPlanProgress 累积同一阶段', () => {
    const store = useChatStreamStore.getState();
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'progress',
      kind: 'thinking',
      text: 'a',
    });
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'done',
      kind: 'message',
      text: 'b',
    });
    const slots = selectSessionSlots(useChatStreamStore.getState(), 's1');
    expect(slots.planProgress).toHaveLength(1);
    expect(slots.planProgress?.[0].status).toBe('done');
    expect(slots.planProgress?.[0].lines.map((l) => l.text)).toEqual(['a', 'b']);
  });

  it('startStream 重置 planProgress 与 preflightPhase', () => {
    const store = useChatStreamStore.getState();
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'started',
      kind: 'message',
      text: '',
    });
    store.setPreflightPhase('s1', 'scout');
    store.startStream('s1', 'm1');
    const slots = selectSessionSlots(useChatStreamStore.getState(), 's1');
    expect(slots.planProgress).toBeNull();
    expect(slots.preflightPhase).toBeNull();
  });

  it('scout detail 的 impact_brief 进入 PlanStageState 且后续缺省事件不抹掉', () => {
    const store = useChatStreamStore.getState();
    store.startStream('s1', 'm1');
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'done',
      kind: 'message',
      text: '侦察完成',
      detail: {
        facts: [{ text: '事实', source: '' }],
        impact_brief: { change_layer: ['commit-effect'], invariants: ['A 不变'] },
      },
    });
    let stage = selectSessionSlots(useChatStreamStore.getState(), 's1').planProgress?.[0];
    expect(stage?.impactBrief).toEqual({
      change_layer: ['commit-effect'],
      invariants: ['A 不变'],
    });
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'done',
      kind: 'message',
      text: '后续事件',
    });
    stage = selectSessionSlots(useChatStreamStore.getState(), 's1').planProgress?.[0];
    expect(stage?.impactBrief).toEqual({
      change_layer: ['commit-effect'],
      invariants: ['A 不变'],
    });
  });

  it('scout detail 的 unchecked 进入 PlanStageState 且后续缺省事件不抹掉', () => {
    const store = useChatStreamStore.getState();
    store.startStream('s1', 'm1');
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'done',
      kind: 'message',
      text: '侦察完成',
      detail: {
        facts: [{ text: '事实', source: '' }],
        unchecked: [{ text: '未能核实缓存 TTL', source: '' }],
      },
    });
    let stage = selectSessionSlots(useChatStreamStore.getState(), 's1').planProgress?.[0];
    expect(stage?.unchecked).toEqual([{ text: '未能核实缓存 TTL', source: '' }]);
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'done',
      kind: 'message',
      text: '后续事件',
    });
    stage = selectSessionSlots(useChatStreamStore.getState(), 's1').planProgress?.[0];
    expect(stage?.unchecked).toEqual([{ text: '未能核实缓存 TTL', source: '' }]);
  });

  it('clearStream 收尾后清空 planProgress', () => {
    const store = useChatStreamStore.getState();
    store.startStream('s1', 'm1');
    store.setPlanProgress('s1', {
      stage: 'scout',
      status: 'done',
      kind: 'message',
      text: 'facts',
    });
    expect(selectSessionSlots(useChatStreamStore.getState(), 's1').planProgress).not.toBeNull();

    store.clearStream('s1', 'm1');
    const slots = selectSessionSlots(useChatStreamStore.getState(), 's1');
    expect(slots.planProgress).toBeNull();
  });
});
