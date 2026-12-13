// src/features/task-center/TaskCenterRuntimeHost.tsx
//
// 常驻轮询宿主 —— 挂在 Layout，永不受侧边栏折叠影响。
// 为什么不在分区里轮询：SiderSection 折叠后 render() 不再调用，
// 后台 shell 退出将永远反映不到任务中心（spec §5.4）。
import { useEffect } from 'react';

import { useRunDirectoryStore } from '../../entities/orchestration/runDirectoryStore';
import { listShells } from '../../shared/api/shellApi';

import { useTaskCenterStore } from './taskCenterStore';
import { useUnifiedTaskStore } from './unifiedTaskStore';

const SHELL_TASK_POLL_MS = 3_000;
const GOAL_POLL_MS = 10_000;
const OFF_PEAK_POLL_MS = 10_000;
const SLOW_SOURCE_POLL_MS = 30_000;

/** M4.2: canonical run 目录轮询 cadence —— 与 shell 轮询同频（实时性优先）。 */
const RUN_DIRECTORY_POLL_MS = SHELL_TASK_POLL_MS;

// X4：固定 cadence 刷新各来源。此前的"仅在存在活动条目时才拉"会让
// 挂载后才产生、且直接进入 failed/终态的任务永远不出现（轮询空窗）。
export function TaskCenterRuntimeHost(): null {
  const registerShell = useTaskCenterStore((s) => s.registerShell);
  const removeMissingShells = useTaskCenterStore((s) => s.removeMissingShells);

  // shell 3s 轮询（沿用旧胶囊的同 cadence 轮询：列出现存 shell、注册新条目、清除已消失条目）
  useEffect(() => {
    let cancelled = false;
    const poll = (): void => {
      listShells()
        .then((shells) => {
          if (cancelled) return;
          for (const shell of shells) {
            registerShell({
              shell_id: shell.shell_id,
              command: shell.command,
              status: shell.status,
              exit_code: shell.exit_code ?? null,
              age_seconds: shell.age_seconds,
            });
          }
          removeMissingShells(shells.map((s) => s.shell_id));
        })
        .catch(() => {
          /* 静默：任务中心是增强信息 */
        });
    };
    poll();
    const timer = window.setInterval(poll, SHELL_TASK_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [registerShell, removeMissingShells]);

  // goal 10s 固定轮询（失败/阻塞目标也必须能被发现）
  useEffect(() => {
    const timer = window.setInterval(() => {
      void useUnifiedTaskStore.getState().refreshGoals();
    }, GOAL_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);

  // todo / scheduled 30s 固定轮询
  useEffect(() => {
    const timer = window.setInterval(() => {
      const { refreshTodos, refreshScheduled } = useUnifiedTaskStore.getState();
      void refreshTodos();
      void refreshScheduled();
    }, SLOW_SOURCE_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);

  // Phase 1 batch 2d: off-peak / jobs 10s 固定轮询
  useEffect(() => {
    const timer = window.setInterval(() => {
      const { refreshOffPeak, refreshJobs } = useUnifiedTaskStore.getState();
      void refreshOffPeak();
      void refreshJobs();
    }, OFF_PEAK_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);

  // M4.2: canonical run 目录 3s 轮询 —— 统一运行视图真相层。store 自带
  // loading 并发保护；失败时保留上一轮数据（任务中心是增强信息）。
  useEffect(() => {
    const { refresh } = useRunDirectoryStore.getState();
    void refresh();
    const timer = window.setInterval(() => {
      void useRunDirectoryStore.getState().refresh();
    }, RUN_DIRECTORY_POLL_MS);
    return () => window.clearInterval(timer);
  }, []);

  // 首屏拉一次三源（不等轮询）
  useEffect(() => {
    void useUnifiedTaskStore.getState().refresh();
  }, []);

  return null;
}
