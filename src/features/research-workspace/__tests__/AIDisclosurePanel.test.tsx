/**
 * AIDisclosurePanel 测试：venue 列表加载、生成声明并展示、复制、错误提示、切换会话重置。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  researchWritingApi,
  type AIDisclosureResult,
} from '../../../shared/api/researchWritingApi';
import { AIDisclosurePanel } from '../components/AIDisclosurePanel';

vi.mock('../../../shared/api/researchWritingApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../shared/api/researchWritingApi')>();
  return {
    ...actual,
    researchWritingApi: {
      ...actual.researchWritingApi,
      listAIDisclosureVenues: vi.fn(),
      generateAIDisclosure: vi.fn(),
    },
  };
});

const mockApi = vi.mocked(researchWritingApi);

function makeResult(overrides: Partial<AIDisclosureResult> = {}): AIDisclosureResult {
  return {
    venue: 'nature',
    venue_name: 'Nature 系刊（Nature Portfolio）',
    language: 'en',
    placement: 'Methods 小节（推荐）或致谢',
    statement: 'AI use disclosure: The authors used Sage for outline generation.',
    uses: [{ key: 'outline', label: 'outline generation' }],
    required_elements: ['工具名称', '使用方式'],
    authorship_rule: 'AI 工具不得列为作者',
    policy_note: '',
    source_url: 'https://www.nature.com/nature/editorial-policies/ai',
    access_date: '2026-04-09',
    ...overrides,
  };
}

describe('AIDisclosurePanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.listAIDisclosureVenues.mockResolvedValue([
      { key: 'generic', name: '通用（未指定期刊）', language: 'en', placement: '' },
      { key: 'nature', name: 'Nature 系刊（Nature Portfolio）', language: 'en', placement: '' },
    ]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('加载 venue 列表并生成声明、复制到剪贴板', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    mockApi.generateAIDisclosure.mockResolvedValue(makeResult());

    render(<AIDisclosurePanel sessionId="s1" />);
    await waitFor(() => expect(mockApi.listAIDisclosureVenues).toHaveBeenCalled());

    fireEvent.change(screen.getByLabelText('目标期刊 / 会议'), {
      target: { value: 'nature' },
    });
    fireEvent.click(screen.getByText('生成 AI 使用声明'));

    await waitFor(() => expect(mockApi.generateAIDisclosure).toHaveBeenCalledWith('s1', 'nature'));
    expect(
      await screen.findByText(/The authors used Sage for outline generation/),
    ).toBeInTheDocument();
    expect(screen.getByText('outline generation')).toBeInTheDocument();
    expect(screen.getByText(/建议放置位置/)).toBeInTheDocument();
    expect(screen.getByText(/必需要素：工具名称/)).toBeInTheDocument();
    expect(screen.getByText(/作者规则：AI 工具不得列为作者/)).toBeInTheDocument();

    fireEvent.click(screen.getByText('复制声明'));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(makeResult().statement));
    expect(await screen.findByText('已复制')).toBeInTheDocument();
  });

  it('生成失败时显示错误提示', async () => {
    mockApi.generateAIDisclosure.mockRejectedValue(new Error('未检测到 AI 使用记录'));

    render(<AIDisclosurePanel sessionId="s1" />);
    fireEvent.click(screen.getByText('生成 AI 使用声明'));

    expect(await screen.findByText('未检测到 AI 使用记录')).toBeInTheDocument();
  });

  it('切换会话时清空旧声明', async () => {
    mockApi.generateAIDisclosure.mockResolvedValue(makeResult());
    const { rerender } = render(<AIDisclosurePanel sessionId="s1" />);
    fireEvent.click(screen.getByText('生成 AI 使用声明'));
    expect(await screen.findByText(/The authors used Sage/)).toBeInTheDocument();

    rerender(<AIDisclosurePanel sessionId="s2" />);
    expect(screen.queryByText(/The authors used Sage/)).toBeNull();
  });

  it('切换会话后旧会话的迟到响应不会覆盖新会话结果', async () => {
    let resolveSlow: (value: AIDisclosureResult) => void = () => {};
    mockApi.generateAIDisclosure
      .mockImplementationOnce(
        () =>
          new Promise<AIDisclosureResult>((resolve) => {
            resolveSlow = resolve;
          }),
      )
      .mockResolvedValueOnce(makeResult({ statement: 'Statement for s2' }));

    const { rerender } = render(<AIDisclosurePanel sessionId="s1" />);
    fireEvent.click(screen.getByText('生成 AI 使用声明'));
    expect(await screen.findByText('生成中...')).toBeInTheDocument();

    rerender(<AIDisclosurePanel sessionId="s2" />);
    fireEvent.click(screen.getByText('生成 AI 使用声明'));
    expect(await screen.findByText('Statement for s2')).toBeInTheDocument();

    resolveSlow(makeResult({ statement: 'Statement for s1' }));
    await waitFor(() => expect(screen.queryByText('Statement for s1')).toBeNull());
    expect(screen.getByText('Statement for s2')).toBeInTheDocument();
  });

  it('可自定义工具名并随请求传入', async () => {
    mockApi.generateAIDisclosure.mockResolvedValue(makeResult());

    render(<AIDisclosurePanel sessionId="s1" />);
    fireEvent.change(screen.getByLabelText('AI 工具名称（可选）'), {
      target: { value: '  GPT-4o  ' },
    });
    fireEvent.click(screen.getByText('生成 AI 使用声明'));

    await waitFor(() =>
      expect(mockApi.generateAIDisclosure).toHaveBeenCalledWith('s1', 'generic', 'GPT-4o'),
    );
  });

  it('剪贴板不可用时提示手动复制（不显示已复制）', async () => {
    const original = navigator.clipboard;
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    mockApi.generateAIDisclosure.mockResolvedValue(makeResult());

    render(<AIDisclosurePanel sessionId="s1" />);
    fireEvent.click(screen.getByText('生成 AI 使用声明'));
    await screen.findByText(/The authors used Sage/);
    fireEvent.click(screen.getByText('复制声明'));

    expect(await screen.findByText(/当前环境不支持剪贴板/)).toBeInTheDocument();
    expect(screen.queryByText('已复制')).toBeNull();
    Object.defineProperty(navigator, 'clipboard', { value: original, configurable: true });
  });

  it('剪贴板写入失败时提示手动复制', async () => {
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
    });
    mockApi.generateAIDisclosure.mockResolvedValue(makeResult());

    render(<AIDisclosurePanel sessionId="s1" />);
    fireEvent.click(screen.getByText('生成 AI 使用声明'));
    await screen.findByText(/The authors used Sage/);
    fireEvent.click(screen.getByText('复制声明'));

    expect(await screen.findByText(/复制失败/)).toBeInTheDocument();
    expect(screen.queryByText('已复制')).toBeNull();
  });

  it('venue 列表加载失败时回退通用选项并可生成', async () => {
    mockApi.listAIDisclosureVenues.mockRejectedValue(new Error('backend down'));
    mockApi.generateAIDisclosure.mockResolvedValue(makeResult({ venue: 'generic' }));

    render(<AIDisclosurePanel sessionId="s1" />);
    const select = screen.getByLabelText('目标期刊 / 会议') as HTMLSelectElement;
    expect(select.value).toBe('generic');
    expect(screen.getByRole('option', { name: '通用（未指定期刊）' })).toBeInTheDocument();

    fireEvent.click(screen.getByText('生成 AI 使用声明'));
    await waitFor(() => expect(mockApi.generateAIDisclosure).toHaveBeenCalledWith('s1', 'generic'));
  });

  it('disabled 时禁用生成、下拉与工具名输入', () => {
    render(<AIDisclosurePanel sessionId="s1" disabled />);
    expect(screen.getByText('生成 AI 使用声明').closest('button')).toBeDisabled();
    expect(screen.getByLabelText('目标期刊 / 会议')).toBeDisabled();
    expect(screen.getByLabelText('AI 工具名称（可选）')).toBeDisabled();
  });
});
