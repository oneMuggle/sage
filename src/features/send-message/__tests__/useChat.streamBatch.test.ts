/**
 * 2026-12-23: useChat 流式增量合批回归 ——
 * 50ms 窗口内多条 content_delta 只触发一次 streaming.content 更新；
 * barrier（如 acting）到达前缓冲必先同步落盘。
 */
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { usePermissionState } from '../../../entities/permission/permissionState';
import { useQuestionState } from '../../../entities/question/questionState';
import {
  DEFAULT_SETTINGS,
  SETTINGS_STORAGE_KEY,
  SETTINGS_VERSION,
} from '../../../entities/setting/types';
import { useSettingsStore } from '../../../features/manage-settings/settingsStore';
import { useStore } from '../../../shared/lib/store';
import { selectSessionSlots, useChatStreamStore } from '../chatStreamStore';
import { useChat } from '../useChat';

const invokeMock = vi.fn().mockResolvedValue(undefined);
const listenMock = vi.fn();
vi.mock('../../../shared/api/desktopInvoke', () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));
vi.mock('../../../shared/api/desktopEvent', () => ({
  listen: (...args: unknown[]) => listenMock(...args),
}));
vi.mock('../../../shared/api/backendRequest', async (importOriginal) => {
  const a = await importOriginal<typeof import('../../../shared/api/backendRequest')>();
  return { ...a, backendRequest: vi.fn().mockRejectedValue(new a.BackendNotAvailableError()) };
});

const VALID_SESSION_ID = '11111111-2222-3333-4444-555555555555';

async function waitForSettingsLoaded(): Promise<void> {
  await act(async () => {
    await useSettingsStore.getState().loadSettings();
  });
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

function seedActiveEndpoint(): void {
  const payload = {
    streaming: true,
    autoMemory: true,
    confirmDelete: true,
    endpoints: [
      {
        id: 'ep-1',
        name: 'Test',
        baseUrl: 'https://api.example.test/v1',
        apiKey: 'sk-test',
        discoveredModels: [],
        lastDiscoveredAt: null,
      },
    ],
    modelSelections: {
      chatModel: { endpointId: 'ep-1', modelId: 'gpt-test' },
      visionModel: { endpointId: null, modelId: null },
      embeddingModel: { endpointId: null, modelId: null },
    },
    maxContext: 4096,
    temperature: 0.7,
    version: SETTINGS_VERSION,
  };
  localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(payload));
  localStorage.setItem('sage-settings.migrated_to_backend', new Date().toISOString());
}

beforeEach(() => {
  invokeMock.mockReset();
  listenMock.mockReset();
  invokeMock.mockResolvedValue(undefined);
  invokeMock.mockResolvedValueOnce({ data: null }); // get_settings
  invokeMock.mockResolvedValueOnce({ session_id: VALID_SESSION_ID, model: null }); // session_get_model
  localStorage.clear();
  useSettingsStore.setState({ settings: { ...DEFAULT_SETTINGS }, isLoading: true });
  useStore.setState({
    sessions: [],
    currentSessionId: VALID_SESSION_ID,
    messages: [],
    isLoading: false,
    contextPressure: null,
  });
  usePermissionState.setState({ currentRequest: null });
  useQuestionState.setState({ currentQuestion: null });
  useChatStreamStore.getState().resetAll();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('useChat 流式增量合批（2026-12-23）', () => {
  it('窗口内多条 content_delta 合并为一次 store 更新；barrier 前缓冲先落盘', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    seedActiveEndpoint();
    invokeMock.mockResolvedValueOnce({ streamId: 'stream-batch' });

    let capturedCb: ((e: { payload: Record<string, unknown> }) => void) | null = null;
    listenMock.mockImplementationOnce(
      async (_name: string, cb: (e: { payload: Record<string, unknown> }) => void) => {
        capturedCb = cb;
        return vi.fn();
      },
    );

    let renders = 0;
    const { result } = renderHook(() => {
      renders += 1;
      return useChat();
    });
    await waitForSettingsLoaded();

    let sendPromise: Promise<void>;
    await act(async () => {
      sendPromise = result.current.sendMessage('hi') as unknown as Promise<void>;
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(capturedCb).not.toBeNull();

    // 记录 streaming.content 每次变化（一次合批 flush = 一次变化）
    const contents: (string | undefined)[] = [];
    const unsub = useChatStreamStore.subscribe((s) => {
      const c = selectSessionSlots(s, VALID_SESSION_ID).streaming?.content;
      if (c !== undefined && contents[contents.length - 1] !== c) contents.push(c);
    });

    act(() => {
      capturedCb!({ payload: { state: 'content_delta', iteration: 1, content: '你' } });
      capturedCb!({ payload: { state: 'content_delta', iteration: 1, content: '好' } });
      capturedCb!({ payload: { state: 'content_delta', iteration: 1, content: '！' } });
    });
    // 合批窗口未到：没有逐条写入
    expect(contents).toHaveLength(0);

    const rendersBeforeFlush = renders;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60);
    });
    expect(contents).toEqual(['你好！']);
    // 首次 flush 把 state 置为 content_delta / iteration 0→1 —— 结构性字段变化，
    // 最多 1 次重渲染（ActiveAgentIndicator 类消费方需要它）。
    expect(renders).toBeLessThanOrEqual(rendersBeforeFlush + 1);

    // §249 订阅拆分：第二次 flush（结构不变、仅 content 追加）只通知流式气泡
    // 叶子（Message 内 overlay 订阅），useChat 的结构切片 shallow 相等 → 零重渲染。
    const rendersBeforeSecondFlush = renders;
    act(() => {
      capturedCb!({ payload: { state: 'content_delta', iteration: 1, content: '再来' } });
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60);
    });
    expect(contents).toEqual(['你好！', '你好！再来']);
    expect(renders).toBe(rendersBeforeSecondFlush);

    // barrier：新一批增量后紧跟 acting —— acting 处理前缓冲同步落盘，
    // 占位符不得覆盖已流式正文（hasRealContent 在 flush 时置位）。
    act(() => {
      capturedCb!({ payload: { state: 'content_delta', iteration: 1, content: '继续' } });
    });
    act(() => {
      capturedCb!({
        payload: {
          state: 'acting',
          iteration: 1,
          tool_call: { function: { name: 'read_file' } },
        },
      });
    });
    expect(
      selectSessionSlots(useChatStreamStore.getState(), VALID_SESSION_ID).streaming?.content,
    ).toBe('你好！再来继续');

    unsub();
    act(() => {
      capturedCb!({ payload: { state: 'done', iteration: 1, content: '你好！再来继续' } });
    });
    await act(async () => {
      await sendPromise!;
    });
  });
});
