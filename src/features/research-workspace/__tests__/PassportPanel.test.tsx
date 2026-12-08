/**
 * PassportPanel 测试：折叠零请求 / 账本徽标 / 导出快照行内展示 /
 * 按路径续接（force + 备注 + 核验结论）/ 待续接条目按 hash 续接 / 空路径禁用提交。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { PassportPanel } from '../components/PassportPanel';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
    recordArtifact: vi.fn(),
    listArtifacts: vi.fn(),
    exportPassport: vi.fn(),
    listBoundaries: vi.fn(),
    resumePassport: vi.fn(),
  },
}));

const mockApi = vi.mocked(researchPipelineApi);

const PIPELINE_STATE: PipelineStateView = {
  project_id: 'project-1',
  current_stage: 'writing',
  status: 'active',
  revision_round: 0,
  checkpoints: [],
  created_at: '2026-12-08T08:00:00+00:00',
  updated_at: '2026-12-08T08:00:00+00:00',
  next_stage_hint: null,
};

function resetStore(): void {
  useResearchWorkspaceStore.setState({
    activeProjectId: 'project-1',
    pipelineState: PIPELINE_STATE,
    passportBoundaries: [],
    passportBoundariesLoading: false,
    passportExporting: false,
    passportResuming: false,
    passportError: null,
    lastPassportExport: null,
    lastPassportResume: null,
  });
}

function expandPanel(): void {
  fireEvent.click(screen.getByText('流水线护照'));
}

describe('PassportPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetStore();
    mockApi.listBoundaries.mockResolvedValue({ entries: [] });
    mockApi.get.mockResolvedValue(PIPELINE_STATE);
  });

  it('折叠时不加载账本，展开后懒加载并显示待续接/已续接徽标', async () => {
    mockApi.listBoundaries.mockResolvedValue({
      entries: [
        {
          seq: 0,
          kind: 'boundary',
          hash: 'aaaaaaaaaaaa',
          consumes_hash: null,
          stage: 'writing',
          next: 'pre_integrity',
          generated_at: '2026-12-08T08:00:00+00:00',
          awaiting_resume: false,
        },
        {
          seq: 1,
          kind: 'resume',
          hash: null,
          consumes_hash: 'aaaaaaaaaaaa',
          stage: 'writing',
          next: null,
          generated_at: '2026-12-08T08:05:00+00:00',
          awaiting_resume: false,
        },
        {
          seq: 2,
          kind: 'boundary',
          hash: 'bbbbbbbbbbbb',
          consumes_hash: null,
          stage: 'literature',
          next: 'planning',
          generated_at: '2026-12-08T09:00:00+00:00',
          awaiting_resume: true,
        },
      ],
    });

    render(<PassportPanel />);

    expect(mockApi.listBoundaries).not.toHaveBeenCalled();

    expandPanel();

    await waitFor(() => expect(mockApi.listBoundaries).toHaveBeenCalledWith('project-1'));
    expect(await screen.findByText('已续接')).toBeInTheDocument();
    expect(screen.getAllByText('待续接').length).toBeGreaterThan(0);
    expect(screen.getByText('1 条待续接')).toBeInTheDocument();
    // aaaa… 同时出现在 boundary 行 hash 与 resume 行 consumes_hash
    expect(screen.getAllByText('aaaaaaaaaaaa').length).toBe(2);
    expect(screen.getByText('bbbbbbbbbbbb')).toBeInTheDocument();
  });

  it('导出快照后行内显示 hash 与路径', async () => {
    mockApi.exportPassport.mockResolvedValue({
      hash: 'deadbeef0001',
      path: '/tmp/passports/passport-deadbeef0001.json',
      stage: 'writing',
      next_stage: 'pre_integrity',
      reset_tag: '[PASSPORT-RESET: hash=deadbeef0001, stage=writing, next=pre_integrity]',
      generated_at: '2026-12-08T08:00:00+00:00',
      artifact_count: 2,
    });

    render(<PassportPanel />);
    expandPanel();

    fireEvent.click(await screen.findByRole('button', { name: /导出快照/ }));

    await waitFor(() =>
      expect(mockApi.exportPassport).toHaveBeenCalledWith('project-1', undefined),
    );
    expect(await screen.findByText('deadbeef0001')).toBeInTheDocument();
    expect(screen.getByText(/passport-deadbeef0001\.json/)).toBeInTheDocument();
  });

  it('按路径续接携带 force 与备注，并展示产物核验结论', async () => {
    mockApi.resumePassport.mockResolvedValue({
      hash: 'deadbeef0001',
      restored_stage: 'writing',
      previous_stage: null,
      ledger_seq: 2,
      verification: {
        status: 'stale',
        artifact_count: 1,
        checked: 0,
        unverified: [],
        missing: ['/ws/old/draft.md'],
        mismatched: [],
      },
    });

    render(<PassportPanel />);
    expandPanel();

    fireEvent.change(screen.getByPlaceholderText(/护照文件绝对路径/), {
      target: { value: '/exports/passport-deadbeef0001.json' },
    });
    fireEvent.change(screen.getByPlaceholderText('续接备注（可选）'), {
      target: { value: '跨机恢复' },
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /覆盖本地状态/ }));
    fireEvent.click(screen.getByRole('button', { name: '续接' }));

    await waitFor(() =>
      expect(mockApi.resumePassport).toHaveBeenCalledWith('project-1', {
        passportPath: '/exports/passport-deadbeef0001.json',
        force: true,
        note: '跨机恢复',
      }),
    );
    expect(await screen.findByText(/已从/)).toBeInTheDocument();
    expect(screen.getByText(/缺失：\/ws\/old\/draft\.md/)).toBeInTheDocument();
    expect(mockApi.get).toHaveBeenCalledWith('project-1');
  });

  it('点击待续接条目的续接按钮按 hash 定位', async () => {
    mockApi.listBoundaries.mockResolvedValue({
      entries: [
        {
          seq: 0,
          kind: 'boundary',
          hash: 'bbbbbbbbbbbb',
          consumes_hash: null,
          stage: 'literature',
          next: 'planning',
          generated_at: '2026-12-08T09:00:00+00:00',
          awaiting_resume: true,
        },
      ],
    });
    mockApi.resumePassport.mockResolvedValue({
      hash: 'bbbbbbbbbbbb',
      restored_stage: 'literature',
      previous_stage: null,
      ledger_seq: 1,
      verification: {
        status: 'verified',
        artifact_count: 0,
        checked: 0,
        unverified: [],
        missing: [],
        mismatched: [],
      },
    });

    render(<PassportPanel />);
    expandPanel();

    fireEvent.click(await screen.findByTitle('用本地导出的护照文件续接'));

    await waitFor(() =>
      expect(mockApi.resumePassport).toHaveBeenCalledWith('project-1', {
        hash: 'bbbbbbbbbbbb',
      }),
    );
  });

  it('路径为空时提交按钮禁用', async () => {
    render(<PassportPanel />);
    expandPanel();

    expect(await screen.findByRole('button', { name: '续接' })).toBeDisabled();
  });
});
