/**
 * Agent Hive group collaboration (rooms) IPC commands — /api/v1/hive/rooms/*.
 *
 * Mirrors backend/api/hive_routes.py. Pure module: relative imports only
 * (see electron/commandRoutes/index.ts rules).
 */
import type { CommandRoute } from '../commands';

const roomBase = (a: Record<string, unknown>) =>
  `/api/v1/hive/rooms/${encodeURIComponent(String(a.room_id ?? a.roomId))}`;

export const hiveRoutes: Record<string, CommandRoute> = {
  hive_rooms_list: {
    method: 'GET',
    path: () => '/api/v1/hive/rooms',
  },

  hive_room_get: {
    method: 'GET',
    path: (a) => roomBase(a),
  },

  hive_room_open: {
    method: 'POST',
    path: () => '/api/v1/hive/rooms',
    body: (a) => ({
      title: a.title,
      seats: a.seats,
      each: a.each ?? false,
      ...(a.cwd ? { cwd: a.cwd } : {}),
    }),
  },

  hive_room_say: {
    method: 'POST',
    path: (a) => `${roomBase(a)}/say`,
    body: (a) => ({
      text: a.text,
      ...(a.to ? { to: a.to } : {}),
      ...(a.by ? { by: a.by } : {}),
    }),
  },

  hive_room_add_task: {
    method: 'POST',
    path: (a) => `${roomBase(a)}/tasks`,
    body: (a) => ({
      title: a.title,
      ...(a.details ? { details: a.details } : {}),
      ...(a.needs ? { needs: a.needs } : {}),
      ...(a.task_id ? { task_id: a.task_id } : {}),
      ...(a.for_seat ? { for_seat: a.for_seat } : {}),
    }),
  },

  hive_room_task_change: {
    method: 'POST',
    path: (a) =>
      `${roomBase(a)}/tasks/${encodeURIComponent(String(a.task_id ?? a.taskId))}/change`,
    body: (a) => ({
      change: a.change,
      ...(a.on_rev ? { on_rev: a.on_rev } : {}),
      ...(a.report ? { report: a.report } : {}),
      ...(a.made ? { made: a.made } : {}),
      ...(a.by ? { by: a.by } : {}),
    }),
  },

  hive_room_pause: {
    method: 'POST',
    path: (a) => `${roomBase(a)}/pause`,
    body: (a) => ({ paused: !!a.paused }),
  },

  hive_room_trouble: {
    method: 'POST',
    path: (a) => `${roomBase(a)}/trouble`,
    body: (a) => ({
      reason: a.reason,
      ...(a.seat_id ? { seat_id: a.seat_id } : {}),
      ...(a.task_id ? { task_id: a.task_id } : {}),
    }),
  },

  hive_room_review: {
    method: 'POST',
    path: (a) => `${roomBase(a)}/review`,
    body: (a) => ({ seat_id: a.seat_id, summary: a.summary }),
  },

  hive_room_finish: {
    method: 'POST',
    path: (a) => `${roomBase(a)}/finish`,
  },

  hive_room_next_offer: {
    method: 'GET',
    path: (a) => {
      const search = new URLSearchParams();
      if (a.offered) search.set('offered', String(a.offered));
      if (a.named) search.set('named', String(a.named));
      const qs = search.toString();
      return `${roomBase(a)}/next-offer${qs ? `?${qs}` : ''}`;
    },
  },
};
