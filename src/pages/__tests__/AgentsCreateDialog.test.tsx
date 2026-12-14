/**
 * Agents 页「新建专家」对话框测试。
 *
 * 回归背景：Electron 渲染进程不支持 window.prompt()，新建专家必须走
 * 受控 Dialog 表单。
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { agentsApi, type AgentProfile } from '../../shared/api';
import { Agents } from '../Agents';

const CREATED_AGENT: AgentProfile = {
  id: 'writer-pro',
  name: 'writer-pro',
  role: 'general',
  description: '',
  system_prompt: '',
  tools: [],
  memory_access: [],
  model_config: { model: '', temperature: 0.7, max_tokens: 0 },
  max_iterations: 20,
  enabled: true,
};

describe('Agents 页新建专家', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(agentsApi, 'list').mockResolvedValue([]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('点击新建专家打开对话框并创建（不使用 window.prompt）', async () => {
    const createSpy = vi.spyOn(agentsApi, 'create').mockResolvedValue(CREATED_AGENT);
    const promptSpy = vi.spyOn(window, 'prompt');

    render(<Agents />);
    fireEvent.click(await screen.findByRole('button', { name: '新建专家' }));

    const dialog = await screen.findByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(within(dialog).getByText('新建专家')).toBeInTheDocument();
    expect(within(dialog).getByText('创建')).toBeDisabled();

    fireEvent.change(within(dialog).getByPlaceholderText('专家 ID'), {
      target: { value: '  writer-pro  ' },
    });
    fireEvent.click(within(dialog).getByText('创建'));

    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
    expect(createSpy.mock.calls[0][0]).toMatchObject({
      id: 'writer-pro',
      name: 'writer-pro',
    });
    expect(promptSpy).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
});
