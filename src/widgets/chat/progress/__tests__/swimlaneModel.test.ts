// src/widgets/chat/progress/__tests__/swimlaneModel.test.ts
import { describe, expect, it } from 'vitest';

import type { RunEvent, RunEventEntity, RunEventType } from '../../../../shared/api/orchEvents';
import {
  buildSwimlaneModel,
  computeSwimlaneTicks,
  SWIMLANE_STATUS_LABEL,
  swimlaneSpanPct,
  type SwimlaneTaskHint,
} from '../swimlaneModel';

function evt(
  seq: number,
  event_type: RunEventType,
  occurred_at: number,
  entity: RunEventEntity = {},
  payload: Record<string, unknown> = {},
): RunEvent {
  return {
    event_id: `evt-${seq}`,
    run_id: 'orch-1',
    seq,
    event_type,
    occurred_at,
    producer: 'test',
    producer_generation: 1,
    entity: { task_id: 't1', agent_id: 'code', ...entity },
    payload,
    visibility: 'user',
    schema_version: 'v1',
  };
}

const NO_HINTS: SwimlaneTaskHint[] = [];

describe('buildSwimlaneModel — 任务区间', () => {
  it('task.started → task.succeeded 生成终态任务条', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000, { task_id: 't1' }),
        evt(2, 'task.succeeded', 5_000, { task_id: 't1' }),
      ],
      NO_HINTS,
      9_000,
    );
    expect(model.rows).toHaveLength(1);
    const row = model.rows[0];
    expect(row.taskId).toBe('t1');
    expect(row.status).toBe('done');
    expect(row.start).toBe(1_000);
    expect(row.end).toBe(5_000);
    expect(row.agentId).toBe('code');
    expect(model.hasRunning).toBe(false);
    // 全部终态：domain 不含 now
    expect(model.domainStart).toBe(1_000);
    expect(model.domainEnd).toBe(5_000);
  });

  it('运行中任务 end 为 null，hasRunning=true，domain 延伸到 now', () => {
    const model = buildSwimlaneModel([evt(1, 'task.started', 1_000)], NO_HINTS, 9_000);
    const row = model.rows[0];
    expect(row.status).toBe('running');
    expect(row.start).toBe(1_000);
    expect(row.end).toBeNull();
    expect(model.hasRunning).toBe(true);
    expect(model.domainEnd).toBe(9_000);
  });

  it('task.failed / cancelled / skipped 映射为终态状态', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000, { task_id: 'a' }),
        evt(2, 'task.failed', 2_000, { task_id: 'a' }),
        evt(3, 'task.started', 1_100, { task_id: 'b' }),
        evt(4, 'task.cancelled', 2_100, { task_id: 'b' }),
        evt(5, 'task.started', 1_200, { task_id: 'c' }),
        evt(6, 'task.skipped', 2_200, { task_id: 'c' }),
      ],
      NO_HINTS,
      9_000,
    );
    const byId = new Map(model.rows.map((r) => [r.taskId, r]));
    expect(byId.get('a')?.status).toBe('failed');
    expect(byId.get('b')?.status).toBe('cancelled');
    expect(byId.get('c')?.status).toBe('skipped');
  });

  it('queued/retrying/paused/resumed 状态迁移；queued 无 start 不生成条', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.queued', 1_000, { task_id: 'q' }),
        evt(2, 'task.started', 1_100, { task_id: 'r' }),
        evt(3, 'task.retrying', 1_500, { task_id: 'r' }),
        evt(4, 'task.paused', 2_000, { task_id: 'r' }),
        evt(5, 'task.resumed', 3_000, { task_id: 'r' }),
        evt(6, 'task.started', 3_500, { task_id: 'p' }),
        evt(7, 'task.paused', 4_000, { task_id: 'p' }),
      ],
      NO_HINTS,
      9_000,
    );
    const byId = new Map(model.rows.map((r) => [r.taskId, r]));
    expect(byId.get('q')?.status).toBe('queued');
    expect(byId.get('q')?.start).toBeNull();
    expect(byId.get('r')?.status).toBe('running');
    expect(byId.get('r')?.start).toBe(1_100);
    expect(byId.get('p')?.status).toBe('paused');
  });

  it('无 task.started 时以首个 task.step.started 为起点', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.step.started', 2_000, {
          task_id: 't1',
          step_id: 'tool-1',
          step_name: 'grep',
        }),
      ],
      NO_HINTS,
      9_000,
    );
    const row = model.rows[0];
    expect(row.start).toBe(2_000);
    expect(row.status).toBe('running');
    expect(row.steps).toHaveLength(1);
  });
});

describe('buildSwimlaneModel — 步骤区间', () => {
  it('按 step_id 配对 started → completed/failed，携带 preview', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000),
        evt(2, 'task.step.started', 1_100, { step_id: 'tool-a', step_name: 'grep' }),
        evt(3, 'task.step.completed', 1_600, { step_id: 'tool-a' }, { preview: '3 matches' }),
        evt(4, 'task.step.started', 1_700, { step_id: 'tool-b', step_name: 'bash' }),
        evt(5, 'task.step.failed', 2_100, { step_id: 'tool-b' }, { preview: 'exit 1' }),
        evt(6, 'task.succeeded', 2_500),
      ],
      NO_HINTS,
      9_000,
    );
    const row = model.rows[0];
    expect(row.steps).toHaveLength(2);
    expect(row.steps[0]).toMatchObject({
      stepId: 'tool-a',
      name: 'grep',
      start: 1_100,
      end: 1_600,
      status: 'done',
      preview: '3 matches',
    });
    expect(row.steps[1]).toMatchObject({
      stepId: 'tool-b',
      name: 'bash',
      start: 1_700,
      end: 2_100,
      status: 'failed',
    });
  });

  it('回放丢 entity.step_name 时回退 payload.step_name，再回退 step_id', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000),
        evt(2, 'task.step.started', 1_100, { step_id: 'tool-a' }, { step_name: 'read_file' }),
        evt(3, 'task.step.started', 1_200, { step_id: 'tool-b' }),
        evt(4, 'task.succeeded', 2_000),
      ],
      NO_HINTS,
      9_000,
    );
    const row = model.rows[0];
    expect(row.steps[0].name).toBe('read_file');
    expect(row.steps[1].name).toBe('tool-b');
  });

  it('终态任务未关闭步骤以任务 end 收口；运行中任务保持 end=null', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000, { task_id: 'done-task' }),
        evt(2, 'task.step.started', 1_100, { task_id: 'done-task', step_id: 's1' }),
        evt(3, 'task.failed', 3_000, { task_id: 'done-task' }),
        evt(4, 'task.started', 1_000, { task_id: 'live-task' }),
        evt(5, 'task.step.started', 1_200, { task_id: 'live-task', step_id: 's1' }),
      ],
      NO_HINTS,
      9_000,
    );
    const byId = new Map(model.rows.map((r) => [r.taskId, r]));
    const doneRow = byId.get('done-task');
    expect(doneRow?.steps[0].end).toBe(3_000);
    expect(doneRow?.steps[0].status).toBe('failed');
    const liveRow = byId.get('live-task');
    expect(liveRow?.steps[0].end).toBeNull();
    expect(liveRow?.steps[0].status).toBe('running');
  });
});

describe('buildSwimlaneModel — 等待区间', () => {
  it('waiting_approval → task.started(resume) 关闭等待区间并回到 running', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000),
        evt(2, 'task.waiting_approval', 2_000, {}, { wait_reason: 'approval' }),
        evt(3, 'task.started', 4_000, {}, { resumed_from: 'waiting_approval' }),
        evt(4, 'task.succeeded', 6_000),
      ],
      NO_HINTS,
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('done');
    expect(row.waits).toHaveLength(1);
    expect(row.waits[0]).toMatchObject({ kind: 'approval', start: 2_000, end: 4_000 });
  });

  it('waiting_input → approval_resolved 关闭等待；未闭合等待在终态以 end 收口', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000, { task_id: 'a' }),
        evt(2, 'task.waiting_input', 2_000, { task_id: 'a' }),
        evt(3, 'task.approval_resolved', 3_000, { task_id: 'a' }),
        evt(4, 'task.succeeded', 4_000, { task_id: 'a' }),
        evt(5, 'task.started', 1_000, { task_id: 'b' }),
        evt(6, 'task.waiting_approval', 2_500, { task_id: 'b' }),
        evt(7, 'task.failed', 5_000, { task_id: 'b' }),
      ],
      NO_HINTS,
      9_000,
    );
    const byId = new Map(model.rows.map((r) => [r.taskId, r]));
    expect(byId.get('a')?.waits[0]).toMatchObject({ kind: 'input', start: 2_000, end: 3_000 });
    expect(byId.get('b')?.waits[0]).toMatchObject({ kind: 'approval', start: 2_500, end: 5_000 });
  });
});

describe('buildSwimlaneModel — 任务板提示回退与合并', () => {
  it('无事件任务用 runningSince 起条、延伸到 now', () => {
    const model = buildSwimlaneModel(
      [],
      [
        {
          task_id: 't1',
          agent_id: 'code',
          goal: '修复登录',
          status: 'running',
          runningSince: 2_000,
        },
      ],
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('running');
    expect(row.start).toBe(2_000);
    expect(row.end).toBeNull();
    expect(row.label).toBe('修复登录');
    expect(row.agentId).toBe('code');
    expect(model.hasRunning).toBe(true);
  });

  it('无终态事件但有 duration_ms 的终态任务：end = start + duration_ms', () => {
    const model = buildSwimlaneModel(
      [evt(1, 'task.started', 1_000)],
      [{ task_id: 't1', status: 'done', duration_ms: 4_000 }],
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('done');
    expect(row.start).toBe(1_000);
    expect(row.end).toBe(5_000);
    expect(model.hasRunning).toBe(false);
  });

  it('仅有 plan 提示（无状态无事件）→ queued 行，start 为 null，不出条', () => {
    const model = buildSwimlaneModel(
      [],
      [{ task_id: 't1', agent_id: 'research', goal: '检索资料' }],
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('queued');
    expect(row.start).toBeNull();
    expect(row.label).toBe('检索资料');
  });

  it('事件状态优先于 hint 状态；hint 补 label/agent（事件缺省时）', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000, { task_id: 't1', agent_id: undefined }, { goal: '事件目标' }),
        evt(2, 'task.succeeded', 3_000, { task_id: 't1', agent_id: undefined }),
      ],
      [{ task_id: 't1', agent_id: 'code', goal: 'hint 目标', status: 'running' }],
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('done');
    expect(row.label).toBe('事件目标');
    expect(row.agentId).toBe('code');
  });

  it('忽略 lane.* / run.* / task.step.output_delta / task.reported 等事件', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'lane.running', 500, { task_id: 'ghost', lane_id: 'lane-1' }),
        evt(2, 'run.started', 600, { task_id: 'ghost2' }),
        evt(3, 'task.started', 1_000, { task_id: 't1' }),
        evt(
          4,
          'task.step.output_delta',
          1_100,
          { task_id: 't1' },
          { delta: 'x', stream: 'content' },
        ),
        evt(5, 'task.reported', 1_200, { task_id: 'ghost3' }),
        evt(6, 'run.plan.updated', 1_300, { task_id: 'ghost4' }),
        evt(7, 'task.succeeded', 2_000, { task_id: 't1' }),
      ],
      NO_HINTS,
      9_000,
    );
    expect(model.rows.map((r) => r.taskId)).toEqual(['t1']);
  });

  it('仅 task.step.progress 事件不产生幽灵行', () => {
    const model = buildSwimlaneModel(
      [evt(1, 'task.step.progress', 1_000, { task_id: 'ghost', step_id: 's1' })],
      NO_HINTS,
      9_000,
    );
    expect(model.rows).toEqual([]);
  });
});

describe('buildSwimlaneModel — 排序与时间域', () => {
  it('行按 start 升序（无 start 排尾），同 start 按 task_id', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 3_000, { task_id: 'c' }),
        evt(2, 'task.started', 1_000, { task_id: 'b' }),
        evt(3, 'task.started', 1_000, { task_id: 'a' }),
        evt(4, 'task.succeeded', 4_000, { task_id: 'c' }),
        evt(5, 'task.succeeded', 2_000, { task_id: 'b' }),
        evt(6, 'task.succeeded', 2_000, { task_id: 'a' }),
      ],
      [{ task_id: 'z', status: 'queued' }],
      9_000,
    );
    expect(model.rows.map((r) => r.taskId)).toEqual(['a', 'b', 'c', 'z']);
  });

  it('无任何带 start 的行：domain 为 [now-1s, now]', () => {
    const model = buildSwimlaneModel([], [{ task_id: 'z', status: 'queued' }], 9_000);
    expect(model.domainStart).toBe(8_000);
    expect(model.domainEnd).toBe(9_000);
  });

  it('域宽不足 1s 以 1s 兜底', () => {
    const model = buildSwimlaneModel(
      [evt(1, 'task.started', 1_000), evt(2, 'task.succeeded', 1_200)],
      NO_HINTS,
      9_000,
    );
    expect(model.domainEnd - model.domainStart).toBe(1_000);
  });

  it('终态任务无 duration 时以 start 收口（不出无限延伸到 now 的条）', () => {
    const model = buildSwimlaneModel([evt(1, 'task.succeeded', 2_000)], [], 9_000);
    const row = model.rows[0];
    expect(row.start).toBeNull();
    expect(row.end).toBe(2_000);
    // 无 start 行不影响 hasRunning
    expect(model.hasRunning).toBe(false);
  });

  it('无终态信号且步骤全闭合（处于两步骤之间）→ 视为运行中，不推导 done', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000),
        evt(2, 'task.step.started', 1_100, { step_id: 's1' }),
        evt(3, 'task.step.completed', 1_600, { step_id: 's1' }),
      ],
      NO_HINTS,
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('running');
    expect(row.end).toBeNull();
    expect(model.hasRunning).toBe(true);
    expect(model.domainEnd).toBe(9_000);
  });

  it('hint 终态缺 duration：以最晚步骤端点收口并纳入时间域', () => {
    const model = buildSwimlaneModel(
      [
        evt(1, 'task.started', 1_000),
        evt(2, 'task.step.started', 1_100, { step_id: 's1' }),
        evt(3, 'task.step.completed', 3_100, { step_id: 's1' }),
      ],
      [{ task_id: 't1', status: 'done' }],
      9_000,
    );
    const row = model.rows[0];
    expect(row.status).toBe('done');
    expect(row.end).toBe(3_100);
    expect(model.domainStart).toBe(1_000);
    expect(model.domainEnd).toBe(3_100);
    expect(model.hasRunning).toBe(false);
  });
});

describe('swimlaneSpanPct', () => {
  it('计算百分比并 clamp 到 0–100', () => {
    const model = { domainStart: 1_000, domainEnd: 5_000 };
    expect(swimlaneSpanPct(1_000, 3_000, model)).toEqual({ left: 0, width: 50 });
    expect(swimlaneSpanPct(3_000, 5_000, model)).toEqual({ left: 50, width: 50 });
    // 超界裁剪
    expect(swimlaneSpanPct(500, 7_000, model)).toEqual({ left: 0, width: 100 });
    expect(swimlaneSpanPct(4_500, 9_000, model)).toEqual({ left: 87.5, width: 12.5 });
  });

  it('零宽/反向区间 → width 0', () => {
    const model = { domainStart: 0, domainEnd: 1_000 };
    expect(swimlaneSpanPct(500, 500, model).width).toBe(0);
    expect(swimlaneSpanPct(600, 400, model).width).toBe(0);
  });

  it('左侧部分越界按裁剪后区间计算宽度（不右移右边缘）', () => {
    const model = { domainStart: 1_000, domainEnd: 5_000 };
    expect(swimlaneSpanPct(500, 3_000, model)).toEqual({ left: 0, width: 50 });
    expect(swimlaneSpanPct(500, 600, model).width).toBe(0);
    expect(swimlaneSpanPct(6_000, 7_000, model)).toEqual({ left: 100, width: 0 });
  });
});

describe('computeSwimlaneTicks', () => {
  it('60s 域选出 15s 步长，刻度对齐且标签为相对偏移', () => {
    const ticks = computeSwimlaneTicks(0, 60_000);
    expect(ticks.map((t) => t.label)).toEqual(['0s', '15s', '30s', '45s', '1m00s']);
    expect(ticks[0].pct).toBe(0);
    expect(ticks[2].pct).toBe(50);
    expect(ticks[4].pct).toBeCloseTo(100, 5);
  });

  it('刻度自 domainStart 起相对偏移生成（非整秒起点首个刻度恒为 0%）', () => {
    const start = 1_700_000_000_003; // 非整秒
    const ticks = computeSwimlaneTicks(start, start + 10_000);
    // 10s 域 → 5s 步长：0 / 5s / 10s（恒有 0% 的 0s 刻度）
    expect(ticks.map((t) => t.label)).toEqual(['0s', '5s', '10s']);
    expect(ticks[0]).toMatchObject({ ts: start, pct: 0 });
    expect(ticks[1].ts).toBe(start + 5_000);
    expect(ticks[2].pct).toBeCloseTo(100, 5);
    // 1s 兜底短域：0s / 1s 两端，不再出现右缘 "0s"
    const shortTicks = computeSwimlaneTicks(start, start + 1_000);
    expect(shortTicks.map((t) => t.label)).toEqual(['0s', '1s']);
  });

  it('极小域仍返回至少一个刻度', () => {
    const ticks = computeSwimlaneTicks(0, 300);
    expect(ticks.length).toBeGreaterThanOrEqual(1);
    expect(ticks[0].pct).toBe(0);
  });

  it('刻度数量不超过 maxTicks', () => {
    for (const span of [1_000, 7_000, 60_000, 123_456, 3_600_000, 7_200_000]) {
      const ticks = computeSwimlaneTicks(0, span, 5);
      expect(ticks.length).toBeLessThanOrEqual(5);
      expect(ticks.length).toBeGreaterThanOrEqual(1);
    }
  });
});

describe('SWIMLANE_STATUS_LABEL', () => {
  it('覆盖全部行状态', () => {
    const statuses = [
      'queued',
      'running',
      'waiting',
      'paused',
      'retrying',
      'blocked',
      'done',
      'failed',
      'cancelled',
      'skipped',
    ] as const;
    for (const s of statuses) {
      expect(SWIMLANE_STATUS_LABEL[s]).toBeTruthy();
    }
  });
});
