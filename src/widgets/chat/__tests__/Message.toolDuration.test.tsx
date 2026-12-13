// src/widgets/chat/__tests__/Message.toolDuration.test.tsx
//
// 2026-12-05：通用工具卡显示耗时（数据由 chatStreamStore.appendOrUpdateToolCall
// 写入 durationMs；此前只有 Bash/FileWrite/WebSearch 专用卡渲染）。
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { I18nProvider } from '../../../shared/lib/i18n';
import type { Message as MessageType, ToolCall } from '../../../shared/lib/store';
import { Message } from '../Message';

function assistantMsg(tool_calls: MessageType['tool_calls']): MessageType {
  return {
    id: 'm1',
    session_id: 's',
    role: 'assistant',
    content: '完成',
    created_at: 0,
    tool_calls,
  };
}

function renderWithI18n(ui: React.ReactElement) {
  return render(<I18nProvider defaultLocale="zh">{ui}</I18nProvider>);
}

describe('Message 通用工具卡耗时', () => {
  it('durationMs >= 1s 时显示耗时徽章', () => {
    const tc: ToolCall = {
      id: 'tc-1',
      name: 'custom_tool_xyz',
      args: { query: 'x' },
      result: 'ok',
      durationMs: 1400,
    };

    renderWithI18n(<Message message={assistantMsg([tc])} />);

    expect(screen.getByTestId('tool-duration')).toHaveTextContent('1.4s');
  });

  it('无 durationMs 时不渲染耗时徽章', () => {
    const tc: ToolCall = {
      id: 'tc-2',
      name: 'custom_tool_xyz',
      args: { query: 'x' },
      result: 'ok',
    };

    renderWithI18n(<Message message={assistantMsg([tc])} />);

    expect(screen.queryByTestId('tool-duration')).not.toBeInTheDocument();
  });

  it('运行中的工具显示 spinner 状态', () => {
    const tc: ToolCall = {
      id: 'tc-3',
      name: 'custom_tool_xyz',
      args: { query: 'x' },
    };

    renderWithI18n(<Message message={assistantMsg([tc])} />);

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '运行中');
  });

  it('成功结果切换为完成状态', () => {
    const tc: ToolCall = {
      id: 'tc-4',
      name: 'custom_tool_xyz',
      args: { query: 'x' },
      result: 'ok',
    };

    renderWithI18n(<Message message={assistantMsg([tc])} />);

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '完成');
  });

  it('错误结果切换为失败状态', () => {
    const tc: ToolCall = {
      id: 'tc-5',
      name: 'custom_tool_xyz',
      args: { query: 'x' },
      result: 'Error: boom',
    };

    renderWithI18n(<Message message={assistantMsg([tc])} />);

    expect(screen.getByTestId('tool-status')).toHaveAttribute('aria-label', '失败');
  });
});
