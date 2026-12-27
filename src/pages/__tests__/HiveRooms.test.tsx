/**
 * 群协作页（HiveRooms）组件测试 —— mock desktopInvoke，真实 store/client。
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../shared/api/desktopInvoke', () => ({
  invoke: vi.fn(),
}));

import {
  parseHiveSeats,
  useHiveRoomStore,
} from '../../entities/hive/hiveRoomStore';
import { invoke } from '../../shared/api/desktopInvoke';
import { I18nProvider } from '../../shared/lib/i18n';
import { HiveRooms } from '../HiveRooms';

const invokeMock = invoke as unknown as ReturnType<typeof vi.fn>;

const ROOM_ROW = {
  room_id: 'room-1',
  title: '分析仓库',
  status: 'open',
  each: 0,
  paused: 0,
  created_at: 1,
  updated_at: 2,
};

const VIEW = {
  room_id: 'room-1',
  title: '分析仓库',
  each: false,
  seats: {
    s1: { seat_id: 's1', name: '苜蓿', agent_id: 'researcher' },
  },
  seat_order: ['s1'],
  tasks: {
    t1: {
      task_id: 't1',
      title: '结构盘点',
      needs: [],
      state: 'open',
      rev: 'e4',
      assignee: null,
      tried: [],
    },
  },
  task_order: ['t1'],
  messages: [{ event_id: 'e2', time: 1, by: 'user', text: '开干', to: [] }],
  paused: false,
  troubles: [],
  finished: false,
  rounds: 0,
  round_budget: 60,
  review_complete: false,
};

function renderPage() {
  return render(
    <I18nProvider>
      <HiveRooms />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  useHiveRoomStore.setState({
    rooms: [],
    current: null,
    loading: false,
    loadingRoom: false,
    error: null,
  });
  invokeMock.mockImplementation(async (cmd: string) => {
    switch (cmd) {
      case 'hive_rooms_list':
        return { rooms: [ROOM_ROW] };
      case 'hive_room_get':
        return VIEW;
      case 'hive_room_open':
        return { ...VIEW, room_id: 'room-new', title: '新群' };
      case 'hive_room_task_change':
        return {
          ...VIEW,
          tasks: { t1: { ...VIEW.tasks.t1, state: 'done', rev: 'e5' } },
        };
      case 'hive_room_next_offer':
        return {
          room_id: 'room-1',
          offer: { task_id: 't1', seat_id: 's1', why: 'offer' },
        };
      case 'hive_room_say':
        return VIEW;
      default:
        return {};
    }
  });
});

describe('parseHiveSeats', () => {
  it('解析逗号/空白分隔的成员角色', () => {
    expect(parseHiveSeats('researcher, writer')).toEqual([
      { agent_id: 'researcher' },
      { agent_id: 'writer' },
    ]);
    expect(parseHiveSeats('researcher，writer  coder')).toEqual([
      { agent_id: 'researcher' },
      { agent_id: 'writer' },
      { agent_id: 'coder' },
    ]);
    expect(parseHiveSeats('  ')).toEqual([]);
  });
});

describe('HiveRooms 页面', () => {
  it('加载群列表并选择群后展示视图板', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByText('分析仓库')).toBeTruthy());
    expect(invokeMock).toHaveBeenCalledWith('hive_rooms_list');

    fireEvent.click(screen.getByText('分析仓库'));
    await waitFor(() => expect(screen.getByText('t1 结构盘点')).toBeTruthy());
    expect(invokeMock).toHaveBeenCalledWith('hive_room_get', {
      room_id: 'room-1',
    });
    expect(screen.getByText('开干')).toBeTruthy();
    expect(screen.getByText('s1 苜蓿（researcher）')).toBeTruthy();
  });

  it('任务卡上的「完成」按钮触发 hive_room_task_change', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByText('分析仓库')).toBeTruthy());
    fireEvent.click(screen.getByText('分析仓库'));
    await waitFor(() => expect(screen.getByText('t1 结构盘点')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith(
        'hive_room_task_change',
        expect.objectContaining({
          room_id: 'room-1',
          task_id: 't1',
          change: 'done',
          on_rev: 'e4',
        }),
      );
    });
  });

  it('开群表单提交调用 hive_room_open', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByText('分析仓库')).toBeTruthy());

    fireEvent.change(screen.getByLabelText('群标题（要做什么）'), {
      target: { value: '新群' },
    });
    fireEvent.change(
      screen.getByLabelText('成员角色（逗号分隔，如 researcher, writer）'),
      { target: { value: 'researcher, coder' } },
    );
    fireEvent.click(screen.getByRole('button', { name: '开群' }));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('hive_room_open', {
        title: '新群',
        seats: [{ agent_id: 'researcher' }, { agent_id: 'coder' }],
      });
    });
  });

  it('查看派活建议展示 offer', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByText('分析仓库')).toBeTruthy());
    fireEvent.click(screen.getByText('分析仓库'));
    await waitFor(() => expect(screen.getByText('t1 结构盘点')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: '派活建议' }));
    await waitFor(() => expect(screen.getByText(/t1 → s1/)).toBeTruthy());
  });

  it('勾选 each 模式后开群带 each:true', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByText('分析仓库')).toBeTruthy());

    fireEvent.change(screen.getByLabelText('群标题（要做什么）'), {
      target: { value: '各想各的' },
    });
    fireEvent.click(screen.getByLabelText('各想各的（each 模式）'));
    fireEvent.click(screen.getByRole('button', { name: '开群' }));
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith('hive_room_open', {
        title: '各想各的',
        seats: [
          { agent_id: 'researcher' },
          { agent_id: 'writer' },
        ],
        each: true,
      });
    });
  });

  it('总览统计条展示', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByText('分析仓库')).toBeTruthy());
    expect(
      screen.getByText(/总览：进行中 1 · 已暂停 0 · 已收口 0/),
    ).toBeTruthy();
  });

  it('选中群后每 5s 轮询刷新当前群', async () => {
    vi.useFakeTimers();
    try {
      renderPage();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      fireEvent.click(screen.getByText('分析仓库'));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const getsBefore = invokeMock.mock.calls.filter(
        (c) => c[0] === 'hive_room_get',
      ).length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      const getsAfter = invokeMock.mock.calls.filter(
        (c) => c[0] === 'hive_room_get',
      ).length;
      expect(getsAfter).toBeGreaterThan(getsBefore);
    } finally {
      vi.useRealTimers();
    }
  });
});
