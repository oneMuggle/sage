import type { TaskStatusValue } from '../api/types/chatAndEventTypes';

const AGENT_PALETTE = [
  '#3b82f6', // blue-500
  '#10b981', // emerald-500
  '#f59e0b', // amber-500
  '#8b5cf6', // violet-500
  '#06b6d4', // cyan-500
  '#ec4899', // pink-500
  '#14b8a6', // teal-500
  '#f97316', // orange-500
  '#6366f1', // indigo-500
] as const;

function fnv1a32(str: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

export function agentColorHex(agentId: string): string {
  const idx = fnv1a32(agentId) % AGENT_PALETTE.length;
  return AGENT_PALETTE[idx];
}

export function getStatusLampClass(status: TaskStatusValue): string {
  switch (status) {
    case 'running':
      return 'bg-warning animate-pulse';
    case 'done':
      return 'bg-success';
    case 'failed':
      return 'bg-error';
    case 'queued':
      return 'bg-info';
    case 'cancelled':
    case 'skipped':
      return 'bg-faint';
    default:
      return 'bg-faint';
  }
}
