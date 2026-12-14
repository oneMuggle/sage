/**
 * ResearchWorkspace 测试：ProjectPicker 空态输入与打开项目流程。
 *
 * 回归背景：Electron 渲染进程不支持 window.prompt()，打开项目必须走
 * 受控输入框而非浏览器弹窗。
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ResearchWorkspace } from '../ResearchWorkspace';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

describe('ResearchWorkspace ProjectPicker', () => {
  const originalOpenProject = useResearchWorkspaceStore.getState().openProject;
  let openProjectSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    openProjectSpy = vi.fn();
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      viewingStage: null,
      loading: false,
      error: null,
      openProject: openProjectSpy as unknown as typeof originalOpenProject,
    });
  });

  afterEach(() => {
    useResearchWorkspaceStore.setState({ openProject: originalOpenProject });
    vi.restoreAllMocks();
  });

  it('空态展示输入框，未输入时打开按钮禁用且不调用 prompt', () => {
    const promptSpy = vi.spyOn(window, 'prompt');
    render(
      <MemoryRouter initialEntries={['/research']}>
        <ResearchWorkspace />
      </MemoryRouter>,
    );

    expect(screen.getByRole('heading', { name: '科研流水线' })).toBeInTheDocument();
    expect(screen.getByPlaceholderText('输入项目 ID（UUID）')).toBeInTheDocument();
    expect(screen.getByText('打开项目')).toBeDisabled();

    fireEvent.click(screen.getByText('打开项目'));
    expect(openProjectSpy).not.toHaveBeenCalled();
    expect(promptSpy).not.toHaveBeenCalled();
  });

  it('输入项目 ID 后点击打开项目（自动去空白）', () => {
    render(
      <MemoryRouter initialEntries={['/research']}>
        <ResearchWorkspace />
      </MemoryRouter>,
    );

    const input = screen.getByPlaceholderText('输入项目 ID（UUID）');
    fireEvent.change(input, { target: { value: '  1234-uuid  ' } });
    expect(screen.getByText('打开项目')).not.toBeDisabled();
    fireEvent.click(screen.getByText('打开项目'));

    expect(openProjectSpy).toHaveBeenCalledWith('1234-uuid');
  });

  it('回车提交项目 ID', () => {
    render(
      <MemoryRouter initialEntries={['/research']}>
        <ResearchWorkspace />
      </MemoryRouter>,
    );

    const input = screen.getByPlaceholderText('输入项目 ID（UUID）');
    fireEvent.change(input, { target: { value: 'abc-123' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(openProjectSpy).toHaveBeenCalledWith('abc-123');
  });

  it('返回对话 导航到 /chat', () => {
    render(
      <MemoryRouter initialEntries={['/research']}>
        <Routes>
          <Route path="/research" element={<ResearchWorkspace />} />
          <Route path="/chat" element={<div>chat-page</div>} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByText('返回对话'));
    expect(screen.getByText('chat-page')).toBeInTheDocument();
  });
});
