/**
 * subagentActivity — 会话级"仍在跑的子代理任务数"（P2-Z）。
 *
 * 覆盖：
 *   1. 本会话内存任务板 statuses（running/queued 计数，终态不计）
 *   2. run 目录该会话活跃 run 的任务快照（running/queued/paused；他会话/非活跃 run 忽略）
 *   3. 双源取较大值（防重复计数）
 */
import { beforeEach, describe, expect, it } from 'vitest';

import { useRunDirectoryStore } from '../../../entities/orchestration/runDirectoryStore';
import type { DirectoryRun } from '../../../shared/api/orchRunClient';
import type { TaskStatusEvent } from '../../../shared/api/types/chatAndEventTypes';
import { useChatStreamStore } from '../chatStreamStore';
import { countRunningSubagents } from '../subagentActivity';

const statusEvent = (taskId: string, status: string): TaskStatusEvent =>
  ({
    state: 'task_status',
    run_id: 'orch-1',
    task_id: taskId,
    status,
    agent_id: 'agent-1',
    goal: `goal ${taskId}`,
    error: null,
    output_preview: null,
  }) as TaskStatusEvent;

const run = (over: Partial<DirectoryRun> = {}): DirectoryRun => ({
  run_id: 'orch-1',
  session_id: 's1',
  status: 'running',
  created_at: 900,
  dispatched_at: 950,
  confirmed_at: 940,
  original_request: '整理文献',
  final_summary: null,
  plan: [],
  tasks: [],
  ...over,
});

const dirTask = (taskId: string, status: string) =>
  ({
    task_id: taskId,
    run_id: 'orch-1',
    agent_id: 'agent-1',
    goal: `goal ${taskId}`,
    status,
    retry_count: 0,
    error: null,
    output_preview: null,
    started_at: null,
    finished_at: null,
    used_tokens: null,
    duration_ms: null,
    parent_task_id: null,
    depth: 0,
    retry_of: null,
  }) as unknown as DirectoryRun['tasks'][number];

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
  useRunDirectoryStore.setState({ runs: [], generatedAt: null, loading: false, error: null });
});

describe('countRunningSubagents', () => {
  it('空会话 id / 无数据返回 0', () => {
    expect(countRunningSubagents('')).toBe(0);
    expect(countRunningSubagents('s1')).toBe(0);
  });

  it('内存任务板只计 running/queued，终态不计', () => {
    useChatStreamStore.getState().setTaskBoard('s1', {
      runId: 'orch-1',
      plan: [],
      statuses: {
        t1: statusEvent('t1', 'running'),
        t2: statusEvent('t2', 'queued'),
        t3: statusEvent('t3', 'done'),
        t4: statusEvent('t4', 'failed'),
      },
    });
    expect(countRunningSubagents('s1')).toBe(2);
    expect(countRunningSubagents('other')).toBe(0);
  });

  it('run 目录只计本会话活跃 run 的 running/queued/paused 任务', () => {
    useRunDirectoryStore.setState({
      runs: [
        run({
          tasks: [
            dirTask('t1', 'running'),
            dirTask('t2', 'paused'),
            dirTask('t3', 'queued'),
            dirTask('t4', 'done'),
            dirTask('t5', 'failed'),
          ],
        }),
        run({ run_id: 'orch-old', status: 'completed', tasks: [dirTask('t6', 'running')] }),
        run({ run_id: 'orch-2', session_id: 's2', tasks: [dirTask('t7', 'running')] }),
      ],
    });
    expect(countRunningSubagents('s1')).toBe(3);
    expect(countRunningSubagents('s2')).toBe(1);
  });

  it('双源取较大值而非求和（同一批任务不重复计数）', () => {
    useChatStreamStore.getState().setTaskBoard('s1', {
      runId: 'orch-1',
      plan: [],
      statuses: {
        t1: statusEvent('t1', 'running'),
        t2: statusEvent('t2', 'running'),
      },
    });
    useRunDirectoryStore.setState({
      runs: [
        run({
          tasks: [dirTask('t1', 'running'), dirTask('t2', 'running'), dirTask('t3', 'running')],
        }),
      ],
    });
    // board=2, directory=3 → max=3
    expect(countRunningSubagents('s1')).toBe(3);

    useRunDirectoryStore.setState({ runs: [run({ tasks: [dirTask('t1', 'running')] })] });
    // board=2, directory=1 → max=2
    expect(countRunningSubagents('s1')).toBe(2);
  });
});
