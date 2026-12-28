/**
 * GoalProposalRenderer 测试（v56）：提案解析 + 确认立项交互。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { confirmMock, dismissMock, navigateMock } = vi.hoisted(() => ({
  confirmMock: vi.fn(),
  dismissMock: vi.fn(),
  navigateMock: vi.fn(),
}));

vi.mock('../../../../entities/autonomous-goals/goalApi', () => ({
  confirmGoalProposal: confirmMock,
  dismissGoalProposal: dismissMock,
}));

vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>();
  return { ...actual, useNavigate: () => navigateMock };
});

import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { GoalProposalRenderer, parseGoalProposal } from '../GoalProposalRenderer';

function makeToolCall(result?: string): ToolCall {
  return {
    name: 'goal_draft',
    args: {
      name: '整理文献综述',
      description: '把已收集的文献整理成综述初稿',
      contract: { outcome: '综述初稿', constraints: '不联网' },
      checkpoints: [{ type: 'file', description: '综述文件存在', file_path: 'out/review.md' }],
      quality_gates: [{ command: 'pytest -q' }],
      require_acceptance: true,
    },
    result,
  };
}

const STRUCTURED_RESULT = JSON.stringify({
  success: true,
  content: {
    proposal_id: 'goalprop_0123456789ab',
    proposal: {
      name: '整理文献综述',
      description: '把已收集的文献整理成综述初稿',
      contract: { outcome: '综述初稿', constraints: '不联网' },
      checkpoints: [
        { id: 'cp1', type: 'file', description: '综述文件存在', file_path: 'out/review.md' },
      ],
      quality_gates: [{ command: 'pytest -q' }],
      require_acceptance: true,
    },
  },
  output: '已生成目标立项提案 goalprop_0123456789ab（尚未创建目标）',
});

describe('parseGoalProposal', () => {
  it('从结构化结果解析 proposal_id 与提案内容', () => {
    const parsed = parseGoalProposal(makeToolCall(STRUCTURED_RESULT));
    expect(parsed.proposalId).toBe('goalprop_0123456789ab');
    expect(parsed.payload?.name).toBe('整理文献综述');
    expect(parsed.payload?.checkpoints?.[0]?.description).toBe('综述文件存在');
  });

  it('结果缺失时回落入参 args，并通过正则提取 proposal_id', () => {
    const parsed = parseGoalProposal(
      makeToolCall('已生成目标立项提案 goalprop_0123456789ab（尚未创建目标）'),
    );
    expect(parsed.proposalId).toBe('goalprop_0123456789ab');
    expect(parsed.payload?.name).toBe('整理文献综述');
    expect(parsed.payload?.contract?.outcome).toBe('综述初稿');
  });

  it('无 result 时 proposalId 为 null（仍在生成中）', () => {
    const parsed = parseGoalProposal(makeToolCall(undefined));
    expect(parsed.proposalId).toBeNull();
  });
});

describe('GoalProposalRenderer', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('展示提案内容并在点击「确认立项」后调用 confirm 接口', async () => {
    confirmMock.mockResolvedValue({
      proposal_id: 'goalprop_0123456789ab',
      goal: { id: 'goal_abc123' },
    });
    render(
      <MemoryRouter>
        <I18nProvider>
          <GoalProposalRenderer tc={makeToolCall(STRUCTURED_RESULT)} />
        </I18nProvider>
      </MemoryRouter>,
    );

    // 默认折叠 —— 先展开卡片再断言内容（ToolCallCard 的头部是 role=button 的 div）
    const toggle = screen.getByText('目标立项提案').closest('[role="button"]');
    expect(toggle).not.toBeNull();
    if (toggle) fireEvent.click(toggle);

    expect(screen.getByText('确认立项')).toBeTruthy();
    fireEvent.click(screen.getByText('确认立项'));

    await waitFor(() => expect(confirmMock).toHaveBeenCalledTimes(1));
    expect(confirmMock).toHaveBeenCalledWith('goalprop_0123456789ab');
    // 确认后出现「查看目标」入口
    expect(await screen.findByText('查看目标')).toBeTruthy();
  });
});
