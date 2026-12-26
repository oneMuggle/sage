/**
 * 群协作（Hive Rooms）Zustand store —— 列表 + 当前群视图 + 命令面动作。
 *
 * 命令动作以服务端返回的投影 view 为权威；失败归一化到 error。
 */
import { create } from 'zustand';

import { hiveClient } from '../../shared/api/hiveClient';
import type {
  HiveOfferResponse,
  HiveRoomRow,
  HiveRoomView,
  HiveSeatInput,
  HiveTaskState,
} from '../../shared/api/hiveClient';

/** 解析成员输入（逗号/空白分隔的角色 id 列表）。 */
export function parseHiveSeats(raw: string): Array<{ agent_id: string }> {
  return raw
    .split(/[,，\s]+/)
    .map((part) => part.trim())
    .filter(Boolean)
    .map((agent_id) => ({ agent_id }));
}

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export interface HiveRoomState {
  rooms: HiveRoomRow[];
  current: HiveRoomView | null;
  loading: boolean;
  loadingRoom: boolean;
  error: string | null;
  load: () => Promise<void>;
  selectRoom: (roomId: string) => Promise<void>;
  refreshCurrent: () => Promise<void>;
  createRoom: (
    title: string,
    seats: HiveSeatInput[],
    each?: boolean,
  ) => Promise<string | null>;
  addTask: (roomId: string, title: string) => Promise<void>;
  changeTask: (
    roomId: string,
    taskId: string,
    change: HiveTaskState,
    opts?: { onRev?: string; by?: string; report?: { summary: string } },
  ) => Promise<void>;
  say: (roomId: string, text: string) => Promise<void>;
  setPaused: (roomId: string, paused: boolean) => Promise<void>;
  review: (roomId: string, seatId: string, summary: string) => Promise<void>;
  finish: (roomId: string) => Promise<void>;
  nextOffer: (roomId: string) => Promise<HiveOfferResponse | null>;
  clearError: () => void;
}

export const useHiveRoomStore = create<HiveRoomState>((set, get) => ({
  rooms: [],
  current: null,
  loading: false,
  loadingRoom: false,
  error: null,

  async load() {
    if (get().loading) return;
    set({ loading: true, error: null });
    try {
      const rooms = await hiveClient.listRooms();
      set({ rooms, loading: false });
    } catch (err) {
      set({ loading: false, error: errText(err) });
    }
  },

  async selectRoom(roomId) {
    set({ loadingRoom: true, error: null });
    try {
      const view = await hiveClient.getRoom(roomId);
      set({ current: view, loadingRoom: false });
    } catch (err) {
      set({ loadingRoom: false, error: errText(err) });
    }
  },

  async refreshCurrent() {
    const cur = get().current;
    if (!cur) return;
    await get().selectRoom(cur.room_id);
  },

  async createRoom(title, seats, each) {
    set({ error: null });
    try {
      const view = await hiveClient.openRoom({
        title,
        seats,
        ...(each ? { each: true } : {}),
      });
      set({ current: view });
      await get().load();
      return view.room_id;
    } catch (err) {
      set({ error: errText(err) });
      return null;
    }
  },

  async addTask(roomId, title) {
    set({ error: null });
    try {
      set({ current: await hiveClient.addTask(roomId, title) });
    } catch (err) {
      set({ error: errText(err) });
    }
  },

  async changeTask(roomId, taskId, change, opts) {
    set({ error: null });
    try {
      set({
        current: await hiveClient.changeTask(roomId, taskId, change, opts),
      });
    } catch (err) {
      set({ error: errText(err) });
    }
  },

  async say(roomId, text) {
    set({ error: null });
    try {
      set({ current: await hiveClient.say(roomId, text) });
    } catch (err) {
      set({ error: errText(err) });
    }
  },

  async setPaused(roomId, paused) {
    set({ error: null });
    try {
      set({ current: await hiveClient.setPaused(roomId, paused) });
    } catch (err) {
      set({ error: errText(err) });
    }
  },

  async review(roomId, seatId, summary) {
    set({ error: null });
    try {
      set({ current: await hiveClient.review(roomId, seatId, summary) });
    } catch (err) {
      set({ error: errText(err) });
    }
  },

  async finish(roomId) {
    set({ error: null });
    try {
      set({ current: await hiveClient.finish(roomId) });
    } catch (err) {
      set({ error: errText(err) });
    }
  },

  async nextOffer(roomId) {
    set({ error: null });
    try {
      return await hiveClient.nextOffer(roomId);
    } catch (err) {
      set({ error: errText(err) });
      return null;
    }
  },

  clearError() {
    set({ error: null });
  },
}));
