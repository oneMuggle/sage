/**
 * 群协作 store（useHiveRoomStore）单测 —— mock hiveClient。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../shared/api/hiveClient', () => ({
  hiveClient: {
    listRooms: vi.fn(),
    getRoom: vi.fn(),
    openRoom: vi.fn(),
    say: vi.fn(),
    addTask: vi.fn(),
    changeTask: vi.fn(),
    setPaused: vi.fn(),
    review: vi.fn(),
    finish: vi.fn(),
    nextOffer: vi.fn(),
  },
}));

import { hiveClient } from '../../../shared/api/hiveClient';
import type { HiveRoomView } from '../../../shared/api/hiveClient';
import { useHiveRoomStore } from '../hiveRoomStore';

const client = hiveClient as unknown as Record<string, ReturnType<typeof vi.fn>>;

function makeView(overrides: Partial<HiveRoomView> = {}): HiveRoomView {
  return {
    room_id: 'room-1',
    title: '分析仓库',
    each: false,
    seats: {
      s1: { seat_id: 's1', name: '苜蓿', agent_id: 'researcher' },
    },
    seat_order: ['s1'],
    tasks: {},
    task_order: [],
    messages: [],
    paused: false,
    troubles: [],
    finished: false,
    ...overrides,
  };
}

describe('useHiveRoomStore', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useHiveRoomStore.setState({
      rooms: [],
      current: null,
      loading: false,
      loadingRoom: false,
      error: null,
    });
  });

  it('load 拉取群列表', async () => {
    client.listRooms.mockResolvedValue([
      {
        room_id: 'room-1',
        title: '分析仓库',
        status: 'open',
        each: 0,
        paused: 0,
        created_at: 1,
        updated_at: 2,
      },
    ]);
    await useHiveRoomStore.getState().load();
    expect(client.listRooms).toHaveBeenCalledTimes(1);
    const state = useHiveRoomStore.getState();
    expect(state.rooms).toHaveLength(1);
    expect(state.rooms[0].title).toBe('分析仓库');
    expect(state.loading).toBe(false);
  });

  it('load 失败把错误归一化到 error', async () => {
    client.listRooms.mockRejectedValue(new Error('network down'));
    await useHiveRoomStore.getState().load();
    const state = useHiveRoomStore.getState();
    expect(state.error).toBe('network down');
    expect(state.loading).toBe(false);
  });

  it('selectRoom 拉取群视图并设置 current', async () => {
    client.getRoom.mockResolvedValue(makeView());
    await useHiveRoomStore.getState().selectRoom('room-1');
    expect(client.getRoom).toHaveBeenCalledWith('room-1');
    expect(useHiveRoomStore.getState().current?.room_id).toBe('room-1');
  });

  it('createRoom 开群后刷新列表并返回 room_id', async () => {
    client.openRoom.mockResolvedValue(makeView({ room_id: 'room-9' }));
    client.listRooms.mockResolvedValue([]);
    const roomId = await useHiveRoomStore
      .getState()
      .createRoom('新群', [{ agent_id: 'researcher' }]);
    expect(roomId).toBe('room-9');
    expect(client.openRoom).toHaveBeenCalledWith({
      title: '新群',
      seats: [{ agent_id: 'researcher' }],
    });
    expect(client.listRooms).toHaveBeenCalled();
    expect(useHiveRoomStore.getState().current?.room_id).toBe('room-9');
  });

  it('createRoom 失败返回 null 并记录错误', async () => {
    client.openRoom.mockRejectedValue(new Error('至少需要一名成员'));
    const roomId = await useHiveRoomStore.getState().createRoom('x', []);
    expect(roomId).toBeNull();
    expect(useHiveRoomStore.getState().error).toContain('至少需要一名成员');
  });

  it('命令动作以服务端返回的视图更新 current', async () => {
    const afterChange = makeView({
      tasks: {
        t1: {
          task_id: 't1',
          title: '结构盘点',
          needs: [],
          state: 'done',
          rev: 'e7',
          assignee: 's1',
          tried: [],
        },
      },
      task_order: ['t1'],
    });
    client.changeTask.mockResolvedValue(afterChange);
    await useHiveRoomStore
      .getState()
      .changeTask('room-1', 't1', 'done', { onRev: 'e5', by: 'seat:s1' });
    expect(client.changeTask).toHaveBeenCalledWith('room-1', 't1', 'done', {
      onRev: 'e5',
      by: 'seat:s1',
    });
    expect(useHiveRoomStore.getState().current?.tasks.t1.state).toBe('done');

    client.addTask.mockResolvedValue(makeView({ task_order: ['t1'] }));
    await useHiveRoomStore.getState().addTask('room-1', '新任务');
    expect(client.addTask).toHaveBeenCalledWith('room-1', '新任务');

    client.say.mockResolvedValue(
      makeView({
        messages: [
          { event_id: 'e2', time: 1, by: 'user', text: '开干', to: [] },
        ],
      }),
    );
    await useHiveRoomStore.getState().say('room-1', '开干');
    expect(useHiveRoomStore.getState().current?.messages[0].text).toBe('开干');
  });

  it('nextOffer 返回服务端结果（失败返回 null 并记录错误）', async () => {
    client.nextOffer.mockResolvedValue({
      room_id: 'room-1',
      offer: { task_id: 't1', seat_id: 's1', why: 'offer' },
    });
    const resp = await useHiveRoomStore.getState().nextOffer('room-1');
    expect(resp?.offer?.seat_id).toBe('s1');

    client.nextOffer.mockRejectedValue(new Error('boom'));
    const resp2 = await useHiveRoomStore.getState().nextOffer('room-1');
    expect(resp2).toBeNull();
    expect(useHiveRoomStore.getState().error).toBe('boom');
  });
});
