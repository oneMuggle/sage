/**
 * 2026-12-24 (§249): SessionItem 结构性订阅 —— 流式 content/reasoning flush
 * 不触发侧边栏会话项重渲染（跨页面常驻），结构变化（retryInfo 等）才重渲染。
 */
import { act, render } from '@testing-library/react';
import { Profiler } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import { I18nProvider } from '../../../shared/lib/i18n';
import type { Session } from '../../../shared/lib/store';
import { SessionItem } from '../SessionItem';

const session: Session = {
  id: 's-1',
  title: '流式会话',
  created_at: 1_750_000_000_000,
  updated_at: 1_750_000_000_000,
  last_message_at: null,
  message_count: 0,
  is_pinned: false,
};

beforeEach(() => {
  useChatStreamStore.getState().resetAll();
});

describe('SessionItem 流式订阅拆分（§249）', () => {
  it('content/reasoning flush 不重渲染；retryInfo 写入（结构字段）才重渲染', () => {
    useChatStreamStore.getState().startStream('s-1', 'm-1');
    let commits = 0;
    render(
      <I18nProvider defaultLocale="zh">
        <Profiler
          id="session-item"
          onRender={() => {
            commits += 1;
          }}
        >
          <SessionItem session={session} isActive={false} onSelect={vi.fn()} onDelete={vi.fn()} />
        </Profiler>
      </I18nProvider>,
    );
    const base = commits;

    act(() => {
      useChatStreamStore.getState().applyStreamDelta('s-1', 'm-1', {
        contentDelta: '正文',
        reasoningDelta: '想法',
      });
    });
    expect(commits).toBe(base);

    act(() => {
      useChatStreamStore.getState().setRetryInfo('s-1', 'm-1', {
        attempt: 1,
        max_attempts: 2,
        error_type: 'timeout',
        error_message: '超时',
        delay: 1,
      });
    });
    expect(commits).toBeGreaterThan(base);
  });
});
