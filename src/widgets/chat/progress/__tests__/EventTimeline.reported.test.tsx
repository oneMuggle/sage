// @vitest-environment jsdom
/**
 * P2-S（2026-12-16）：EventTimeline 对 task.reported 的标签与预览。
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { RunEvent } from '../../../../shared/api/orchEvents';
import { EventTimeline } from '../EventTimeline';

function reportedEvent(): RunEvent {
  return {
    event_id: 'evt-reported-1',
    seq: 5,
    event_type: 'task.reported',
    occurred_at: 1_000_000,
    producer: 'subagent-runner',
    producer_generation: 1,
    entity: { task_id: 't1', agent_id: 'researcher' },
    payload: { summary: '已定位根因在解析层', status: 'partial' },
    visibility: 'user',
    schema_version: 'run-events@1.0',
  } as unknown as RunEvent;
}

describe('EventTimeline — task.reported (P2-S)', () => {
  it('渲染「子代理汇报」标签与 summary 预览', () => {
    render(<EventTimeline events={[reportedEvent()]} />);
    const item = screen.getByTestId('event-timeline-item-evt-reported-1');
    expect(item.textContent).toContain('子代理汇报');
    expect(item.textContent).toContain('已定位根因在解析层');
  });
});
