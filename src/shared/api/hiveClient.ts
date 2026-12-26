/**
 * Agent Hive 群协作（rooms）API client —— /api/v1/hive/rooms/*（经 IPC invoke）。
 *
 * 命令定义在 electron/commandRoutes/hive.ts；后端见 backend/api/hive_routes.py。
 */
import { invoke } from './desktopInvoke';

export type HiveTaskState = 'open' | 'doing' | 'need' | 'done';

export interface HiveSeat {
  seat_id: string;
  name: string;
  agent_id: string;
  last_dispatch_id?: string | null;
  afresh_event?: string | null;
}

export interface HiveTask {
  task_id: string;
  title: string;
  details?: string;
  needs: string[];
  for_seat?: string | null;
  state: HiveTaskState;
  rev: string;
  assignee?: string | null;
  tried: string[];
  report?: { summary: string; checks?: string[]; remaining?: string[] } | null;
  made?: string[];
}

export interface HiveRoomMessage {
  event_id?: string;
  time?: number;
  by: string;
  text: string;
  to: string[];
}

export interface HiveRoomTrouble {
  event_id?: string;
  time?: number;
  seat_id?: string | null;
  task_id?: string | null;
  reason: string;
}

export interface HiveRoomReview {
  event_id: string;
  time: number;
  seat_id: string;
  summary: string;
}

export interface HiveRoomView {
  room_id: string;
  title: string;
  cwd?: string | null;
  each: boolean;
  seats: Record<string, HiveSeat>;
  seat_order: string[];
  tasks: Record<string, HiveTask>;
  task_order: string[];
  messages: HiveRoomMessage[];
  paused: boolean;
  troubles: HiveRoomTrouble[];
  reviews?: HiveRoomReview[];
  review_complete?: boolean;
  rounds?: number;
  round_budget?: number;
  round_budget_exhausted?: boolean;
  finished: boolean;
  finished_event?: string | null;
  rev?: string | null;
}

export interface HiveRoomRow {
  room_id: string;
  title: string;
  cwd?: string | null;
  each: number | boolean;
  status: string;
  created_at: number;
  updated_at: number;
  paused: number | boolean;
  finished_at?: number | null;
}

export interface HiveOffer {
  task_id: string;
  seat_id: string;
  why: string;
}

export interface HiveOfferResponse {
  room_id: string;
  offer: HiveOffer | null;
  reason?: string;
}

export interface HiveSeatInput {
  agent_id: string;
  name?: string;
}

export const hiveClient = {
  /** GET /api/v1/hive/rooms */
  async listRooms(): Promise<HiveRoomRow[]> {
    const resp = await invoke<{ rooms: HiveRoomRow[] }>('hive_rooms_list');
    return resp?.rooms ?? [];
  },

  /** GET /api/v1/hive/rooms/{room_id} */
  getRoom(roomId: string): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_get', { room_id: roomId });
  },

  /** POST /api/v1/hive/rooms */
  openRoom(args: {
    title: string;
    seats: HiveSeatInput[];
    each?: boolean;
    cwd?: string;
  }): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_open', { ...args });
  },

  /** POST /api/v1/hive/rooms/{room_id}/say */
  say(roomId: string, text: string, to?: string[]): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_say', {
      room_id: roomId,
      text,
      ...(to && to.length ? { to } : {}),
    });
  },

  /** POST /api/v1/hive/rooms/{room_id}/tasks */
  addTask(
    roomId: string,
    title: string,
    opts?: { details?: string; needs?: string[]; forSeat?: string },
  ): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_add_task', {
      room_id: roomId,
      title,
      ...(opts?.details ? { details: opts.details } : {}),
      ...(opts?.needs ? { needs: opts.needs } : {}),
      ...(opts?.forSeat ? { for_seat: opts.forSeat } : {}),
    });
  },

  /** POST /api/v1/hive/rooms/{room_id}/tasks/{task_id}/change */
  changeTask(
    roomId: string,
    taskId: string,
    change: HiveTaskState,
    opts?: { onRev?: string; report?: { summary: string }; by?: string },
  ): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_task_change', {
      room_id: roomId,
      task_id: taskId,
      change,
      ...(opts?.onRev ? { on_rev: opts.onRev } : {}),
      ...(opts?.report ? { report: opts.report } : {}),
      ...(opts?.by ? { by: opts.by } : {}),
    });
  },

  /** POST /api/v1/hive/rooms/{room_id}/pause */
  setPaused(roomId: string, paused: boolean): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_pause', { room_id: roomId, paused });
  },

  /** POST /api/v1/hive/rooms/{room_id}/review */
  review(roomId: string, seatId: string, summary: string): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_review', {
      room_id: roomId,
      seat_id: seatId,
      summary,
    });
  },

  /** POST /api/v1/hive/rooms/{room_id}/finish */
  finish(roomId: string): Promise<HiveRoomView> {
    return invoke<HiveRoomView>('hive_room_finish', { room_id: roomId });
  },

  /** GET /api/v1/hive/rooms/{room_id}/next-offer */
  nextOffer(
    roomId: string,
    offered?: string[],
    named?: string[],
  ): Promise<HiveOfferResponse> {
    return invoke<HiveOfferResponse>('hive_room_next_offer', {
      room_id: roomId,
      ...(offered && offered.length ? { offered: offered.join(',') } : {}),
      ...(named && named.length ? { named: named.join(',') } : {}),
    });
  },
};
