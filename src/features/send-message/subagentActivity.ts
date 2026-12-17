// src/features/send-message/subagentActivity.ts
//
// P2-Z (2026-12-17): 会话级"仍在跑的子代理任务数"事实供给 —— 供主进程通知
// 协调器做"子代理在跑抑制父完成通知"判定（sage:session:notify activeSubagents）。
//
// 双源聚合取较大值（防同一批任务被双源重复计数）：
//   1. chatStreamStore 本会话内存任务板（实时 task_status 事件，流内最鲜）；
//   2. runDirectoryStore 该会话活跃 run 的任务快照（跨会话/重载兜底，3s 轮询）。
//
// 背景：dispatch_subagents(background=true) 会让父轮次先结束（流 done），后台
// 子代理仍在跑 —— 此时弹父会话「已完成」通知会误导。

import { useRunDirectoryStore } from '../../entities/orchestration/runDirectoryStore';

import { useChatStreamStore } from './chatStreamStore';

/** 视为"在跑"的任务板状态：已派发未终态（queued = 已入队、尚未开跑）。 */
const RUNNING_BOARD_STATUSES: ReadonlySet<string> = new Set(['running', 'queued']);

/** run 目录快照里视为"在跑"的 orch_tasks 状态。 */
const RUNNING_DIRECTORY_STATUSES: ReadonlySet<string> = new Set(['running', 'queued', 'paused']);

/**
 * 统计该会话仍在跑的子代理任务数。无会话/无任务返回 0。
 * 两个数据源都可能缺数据（会话未加载 / 目录未轮询过），取较大值。
 */
export function countRunningSubagents(sessionId: string): number {
  if (!sessionId) return 0;

  let fromBoard = 0;
  const slots = useChatStreamStore.getState().sessions[sessionId];
  const statuses = slots?.taskBoard?.statuses;
  if (statuses) {
    for (const event of Object.values(statuses)) {
      if (event && RUNNING_BOARD_STATUSES.has(event.status)) {
        fromBoard += 1;
      }
    }
  }

  let fromDirectory = 0;
  for (const run of useRunDirectoryStore.getState().runs) {
    if (run.session_id !== sessionId || run.status !== 'running') continue;
    for (const task of run.tasks) {
      if (RUNNING_DIRECTORY_STATUSES.has(task.status)) {
        fromDirectory += 1;
      }
    }
  }

  return Math.max(fromBoard, fromDirectory);
}
