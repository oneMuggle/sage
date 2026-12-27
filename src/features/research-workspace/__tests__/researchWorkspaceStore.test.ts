/**
 * researchWorkspaceStore 单元测试（M6）。
 *
 * 覆盖：项目打开（get/init 兜底/失败）、阶段推进、资料乐观更新与回滚、
 * 大纲增删改移、draft/审稿报告/修订会话共享态、关闭重置。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ProjectMaterial } from '../../../shared/api/projectApi';
import { projectApi } from '../../../shared/api/projectApi';
import { researchPipelineApi } from '../../../shared/api/researchPipelineApi';
import { findPendingCheckpoint, useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { CheckpointView, PipelineStateView } from '../types';

vi.mock('../../../shared/api/researchPipelineApi', () => ({
  researchPipelineApi: {
    get: vi.fn(),
    init: vi.fn(),
    advance: vi.fn(),
    confirmCheckpoint: vi.fn(),
    skipCheckpoint: vi.fn(),
    integrityCheck: vi.fn(),
    reopen: vi.fn(),
    jump: vi.fn(),
    complete: vi.fn(),
    entrySuggestion: vi.fn(),
    reset: vi.fn(),
    getPlanningOutline: vi.fn(),
    savePlanningOutline: vi.fn(),
  },
}));

vi.mock('../../../shared/api/projectApi', () => ({
  projectApi: {
    listMaterials: vi.fn(),
    updateMaterial: vi.fn(),
    addMaterial: vi.fn(),
    removeMaterial: vi.fn(),
  },
}));

const mockPipeline = vi.mocked(researchPipelineApi);
const mockProject = vi.mocked(projectApi);

function makeState(overrides: Partial<PipelineStateView> = {}): PipelineStateView {
  return {
    project_id: 'project-1',
    current_stage: 'ideation',
    status: 'active',
    revision_round: 0,
    checkpoints: [],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    next_stage_hint: null,
    ...overrides,
  };
}

function makeCheckpoint(overrides: Partial<CheckpointView> = {}): CheckpointView {
  return {
    id: 'cp-1',
    project_id: 'project-1',
    stage: 'ideation',
    status: 'pending',
    created_at: '2026-12-04T00:00:00Z',
    confirmed_at: null,
    user_decision: null,
    revision_round: 0,
    note: null,
    ...overrides,
  };
}

function makeMaterial(overrides: Partial<ProjectMaterial> = {}): ProjectMaterial {
  return {
    id: 'm1',
    projectId: 'project-1',
    sourceMessageId: null,
    contentHash: 'hash-1',
    content: '示例文献文本',
    status: 'ready',
    wikiPagePath: null,
    errorMessage: null,
    createdAt: 1,
    enabled: true,
    ...overrides,
  };
}

describe('researchWorkspaceStore', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockPipeline.getPlanningOutline.mockResolvedValue({
      project_id: 'project-1',
      items: [],
      updated_at: null,
    });
    mockPipeline.savePlanningOutline.mockResolvedValue({
      project_id: 'project-1',
      items: [],
      updated_at: '2026-12-18T00:00:00+00:00',
    });
    useResearchWorkspaceStore.setState({
      activeProjectId: null,
      pipelineState: null,
      sourcePanelOpen: true,
      viewingStage: null,
      loading: false,
      error: null,
      materials: [],
      materialsLoading: false,
      materialsError: null,
      outline: [],
      draft: '',
      peerReviewReport: null,
      revisionSession: null,
    });
  });

  describe('openProject', () => {
    it('拉取已有流水线状态', async () => {
      const state = makeState({ current_stage: 'planning' });
      mockPipeline.get.mockResolvedValue(state);

      await useResearchWorkspaceStore.getState().openProject('project-1');

      const store = useResearchWorkspaceStore.getState();
      expect(mockPipeline.get).toHaveBeenCalledWith('project-1');
      expect(mockPipeline.init).not.toHaveBeenCalled();
      expect(store.activeProjectId).toBe('project-1');
      expect(store.pipelineState).toEqual(state);
      expect(store.loading).toBe(false);
      expect(store.error).toBeNull();
    });

    it('get 失败时回退到 init', async () => {
      const state = makeState();
      mockPipeline.get.mockRejectedValue(new Error('not found'));
      mockPipeline.init.mockResolvedValue(state);

      await useResearchWorkspaceStore.getState().openProject('project-1');

      expect(mockPipeline.init).toHaveBeenCalledWith('project-1');
      expect(useResearchWorkspaceStore.getState().pipelineState).toEqual(state);
    });

    it('指定起始阶段时以 startStage 初始化', async () => {
      const state = makeState({ current_stage: 'review' });
      mockPipeline.get.mockRejectedValue(new Error('not found'));
      mockPipeline.init.mockResolvedValue(state);

      await useResearchWorkspaceStore.getState().openProject('project-1', 'review');

      expect(mockPipeline.init).toHaveBeenCalledWith('project-1', 'review');
      expect(useResearchWorkspaceStore.getState().pipelineState).toEqual(state);
    });

    it('get 与 init 都失败时记录错误', async () => {
      mockPipeline.get.mockRejectedValue(new Error('not found'));
      mockPipeline.init.mockRejectedValue(new Error('init boom'));

      await useResearchWorkspaceStore.getState().openProject('project-1');

      const store = useResearchWorkspaceStore.getState();
      expect(store.pipelineState).toBeNull();
      expect(store.error).toBe('init boom');
      expect(store.loading).toBe(false);
    });

    it('打开新项目时重置上一个项目的本地态', () => {
      useResearchWorkspaceStore.setState({
        draft: '旧稿',
        outline: [{ id: 'o1', title: '旧大纲', level: 1 }],
        viewingStage: 'writing',
      });
      mockPipeline.get.mockResolvedValue(makeState());

      void useResearchWorkspaceStore.getState().openProject('project-2');

      const store = useResearchWorkspaceStore.getState();
      expect(store.draft).toBe('');
      expect(store.outline).toEqual([]);
      expect(store.viewingStage).toBeNull();
    });
  });

  describe('advanceStage', () => {
    it('无激活项目时是 no-op', async () => {
      await useResearchWorkspaceStore.getState().advanceStage({ integrityPassed: true });
      expect(mockPipeline.advance).not.toHaveBeenCalled();
    });

    it('成功推进后替换状态并清空 viewingStage', async () => {
      const next = makeState({ current_stage: 'literature' });
      mockPipeline.advance.mockResolvedValue(next);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        viewingStage: 'ideation',
      });

      await useResearchWorkspaceStore.getState().advanceStage({ integrityPassed: true });

      const store = useResearchWorkspaceStore.getState();
      expect(mockPipeline.advance).toHaveBeenCalledWith('project-1', { integrityPassed: true });
      expect(store.pipelineState).toEqual(next);
      expect(store.viewingStage).toBeNull();
      expect(store.loading).toBe(false);
    });

    it('推进失败时记录错误并结束 loading', async () => {
      mockPipeline.advance.mockRejectedValue(new Error('reject 决策无法推进'));
      useResearchWorkspaceStore.setState({ activeProjectId: 'project-1' });

      await useResearchWorkspaceStore.getState().advanceStage({ decision: 'reject' });

      const store = useResearchWorkspaceStore.getState();
      expect(store.error).toBe('reject 决策无法推进');
      expect(store.loading).toBe(false);
    });
  });

  describe('completeStageAndAdvance', () => {
    it('先确认当前 pending checkpoint 再推进', async () => {
      const confirmedState = makeState({
        checkpoints: [makeCheckpoint({ status: 'confirmed', note: 'ok' })],
      });
      const next = makeState({ current_stage: 'literature' });
      mockPipeline.confirmCheckpoint.mockResolvedValue(confirmedState);
      mockPipeline.advance.mockResolvedValue(next);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        pipelineState: makeState({ checkpoints: [makeCheckpoint()] }),
      });

      await useResearchWorkspaceStore.getState().completeStageAndAdvance({ note: 'ok' });

      expect(mockPipeline.confirmCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', {
        decision: undefined,
        note: 'ok',
      });
      expect(mockPipeline.advance).toHaveBeenCalledWith('project-1', {
        decision: undefined,
        integrityPassed: undefined,
      });
      expect(useResearchWorkspaceStore.getState().pipelineState).toEqual(next);
      expect(useResearchWorkspaceStore.getState().loading).toBe(false);
    });

    it('confirm 失败时不发起 advance', async () => {
      mockPipeline.confirmCheckpoint.mockRejectedValue(new Error('confirm boom'));
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        pipelineState: makeState({ checkpoints: [makeCheckpoint()] }),
      });

      await useResearchWorkspaceStore.getState().completeStageAndAdvance();

      expect(mockPipeline.advance).not.toHaveBeenCalled();
      const store = useResearchWorkspaceStore.getState();
      expect(store.error).toBe('confirm boom');
      expect(store.loading).toBe(false);
    });

    it('checkpoint 已决策时跳过 confirm 直接推进', async () => {
      const next = makeState({ current_stage: 'literature' });
      mockPipeline.advance.mockResolvedValue(next);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        pipelineState: makeState({
          checkpoints: [makeCheckpoint({ status: 'confirmed' })],
        }),
      });

      await useResearchWorkspaceStore.getState().completeStageAndAdvance();

      expect(mockPipeline.confirmCheckpoint).not.toHaveBeenCalled();
      expect(mockPipeline.advance).toHaveBeenCalledWith('project-1', {
        decision: undefined,
        integrityPassed: undefined,
      });
      expect(useResearchWorkspaceStore.getState().pipelineState).toEqual(next);
    });
  });

  describe('skipStageAndAdvance', () => {
    it('空理由时拒绝且不调用 API', async () => {
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        pipelineState: makeState({ checkpoints: [makeCheckpoint()] }),
      });

      await useResearchWorkspaceStore.getState().skipStageAndAdvance('   ');

      expect(mockPipeline.skipCheckpoint).not.toHaveBeenCalled();
      expect(useResearchWorkspaceStore.getState().error).toBe('跳过阶段必须填写理由');
    });

    it('跳过成功后推进', async () => {
      const skippedState = makeState({
        checkpoints: [makeCheckpoint({ status: 'skipped', note: '导师指定' })],
      });
      const next = makeState({ current_stage: 'literature' });
      mockPipeline.skipCheckpoint.mockResolvedValue(skippedState);
      mockPipeline.advance.mockResolvedValue(next);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        pipelineState: makeState({ checkpoints: [makeCheckpoint()] }),
      });

      await useResearchWorkspaceStore.getState().skipStageAndAdvance(' 导师指定 ');

      expect(mockPipeline.skipCheckpoint).toHaveBeenCalledWith('project-1', 'cp-1', '导师指定');
      expect(mockPipeline.advance).toHaveBeenCalledWith('project-1');
      expect(useResearchWorkspaceStore.getState().pipelineState).toEqual(next);
    });
  });

  describe('findPendingCheckpoint', () => {
    it('返回当前阶段的 pending checkpoint', () => {
      const pending = makeCheckpoint();
      const state = makeState({ checkpoints: [pending] });
      expect(findPendingCheckpoint(state)?.id).toBe('cp-1');
    });

    it('已决策或空状态返回 null', () => {
      expect(findPendingCheckpoint(null)).toBeNull();
      expect(
        findPendingCheckpoint(
          makeState({ checkpoints: [makeCheckpoint({ status: 'confirmed' })] }),
        ),
      ).toBeNull();
    });
  });

  describe('UI 状态', () => {
    it('setViewingStage 切换查看阶段', () => {
      useResearchWorkspaceStore.getState().setViewingStage('review');
      expect(useResearchWorkspaceStore.getState().viewingStage).toBe('review');

      useResearchWorkspaceStore.getState().setViewingStage(null);
      expect(useResearchWorkspaceStore.getState().viewingStage).toBeNull();
    });

    it('toggleSourcePanel 翻转侧栏', () => {
      useResearchWorkspaceStore.getState().toggleSourcePanel();
      expect(useResearchWorkspaceStore.getState().sourcePanelOpen).toBe(false);
      useResearchWorkspaceStore.getState().toggleSourcePanel();
      expect(useResearchWorkspaceStore.getState().sourcePanelOpen).toBe(true);
    });

    it('closeWorkspace 清空项目与本地态', () => {
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        pipelineState: makeState(),
        viewingStage: 'writing',
        draft: '稿件',
        outline: [{ id: 'o1', title: '章', level: 1 }],
        peerReviewReport: {
          project_id: 'project-1',
          paper_title: 'T',
          decision: 'accept',
          rationale: '',
          roadmap: [],
          reviewer_reports: [],
          created_at: '2026-12-04T00:00:00Z',
        },
        revisionSession: null,
      });

      useResearchWorkspaceStore.getState().closeWorkspace();

      const store = useResearchWorkspaceStore.getState();
      expect(store.activeProjectId).toBeNull();
      expect(store.pipelineState).toBeNull();
      expect(store.viewingStage).toBeNull();
      expect(store.draft).toBe('');
      expect(store.outline).toEqual([]);
      expect(store.peerReviewReport).toBeNull();
    });
  });

  describe('资料库', () => {
    it('loadMaterials 成功缓存资料', async () => {
      const materials = [makeMaterial()];
      mockProject.listMaterials.mockResolvedValue(materials);
      useResearchWorkspaceStore.setState({ activeProjectId: 'project-1' });

      await useResearchWorkspaceStore.getState().loadMaterials();

      expect(useResearchWorkspaceStore.getState().materials).toEqual(materials);
      expect(useResearchWorkspaceStore.getState().materialsLoading).toBe(false);
    });

    it('loadMaterials 失败记录错误', async () => {
      mockProject.listMaterials.mockRejectedValue(new Error('网络错误'));
      useResearchWorkspaceStore.setState({ activeProjectId: 'project-1' });

      await useResearchWorkspaceStore.getState().loadMaterials();

      expect(useResearchWorkspaceStore.getState().materialsError).toBe('网络错误');
      expect(useResearchWorkspaceStore.getState().materialsLoading).toBe(false);
    });

    it('setMaterialEnabled 成功后采用服务端返回值', async () => {
      const updated = makeMaterial({ enabled: false });
      mockProject.updateMaterial.mockResolvedValue(updated);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        materials: [makeMaterial({ enabled: true })],
      });

      await useResearchWorkspaceStore.getState().setMaterialEnabled('m1', false);

      expect(useResearchWorkspaceStore.getState().materials[0]).toEqual(updated);
      expect(useResearchWorkspaceStore.getState().materialsError).toBeNull();
    });

    it('setMaterialEnabled 失败回滚开关并记录错误', async () => {
      mockProject.updateMaterial.mockRejectedValue(new Error('更新失败'));
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        materials: [makeMaterial({ enabled: true })],
      });

      await useResearchWorkspaceStore.getState().setMaterialEnabled('m1', false);

      const store = useResearchWorkspaceStore.getState();
      expect(store.materials[0].enabled).toBe(true);
      expect(store.materialsError).toBe('更新失败');
    });

    it('addMaterial 忽略空白输入', async () => {
      useResearchWorkspaceStore.setState({ activeProjectId: 'project-1' });

      await useResearchWorkspaceStore.getState().addMaterial('   ');

      expect(mockProject.addMaterial).not.toHaveBeenCalled();
    });

    it('addMaterial 对已存在的 id 不重复追加', async () => {
      const existing = makeMaterial();
      mockProject.addMaterial.mockResolvedValue(existing);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        materials: [existing],
      });

      await useResearchWorkspaceStore.getState().addMaterial('新内容');

      expect(useResearchWorkspaceStore.getState().materials).toHaveLength(1);
    });

    it('removeMaterial 成功后从列表移除', async () => {
      mockProject.removeMaterial.mockResolvedValue(true);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        materials: [makeMaterial({ id: 'm1' }), makeMaterial({ id: 'm2' })],
      });

      await useResearchWorkspaceStore.getState().removeMaterial('m1');

      expect(useResearchWorkspaceStore.getState().materials.map((m) => m.id)).toEqual(['m2']);
    });
  });

  describe('大纲', () => {
    it('addOutlineItem 追加节点并修剪标题', () => {
      useResearchWorkspaceStore.getState().addOutlineItem('  引言  ', 1);
      const outline = useResearchWorkspaceStore.getState().outline;
      expect(outline).toHaveLength(1);
      expect(outline[0].title).toBe('引言');
      expect(outline[0].level).toBe(1);
      expect(outline[0].id).toBeTruthy();
    });

    it('updateOutlineItem 与 removeOutlineItem', () => {
      useResearchWorkspaceStore.setState({ outline: [{ id: 'a', title: '旧', level: 1 }] });

      useResearchWorkspaceStore.getState().updateOutlineItem('a', '新');
      expect(useResearchWorkspaceStore.getState().outline[0].title).toBe('新');

      useResearchWorkspaceStore.getState().removeOutlineItem('a');
      expect(useResearchWorkspaceStore.getState().outline).toEqual([]);
    });

    it('moveOutlineItem 交换相邻节点并忽略越界', () => {
      useResearchWorkspaceStore.setState({
        outline: [
          { id: 'a', title: 'A', level: 1 },
          { id: 'b', title: 'B', level: 1 },
        ],
      });

      useResearchWorkspaceStore.getState().moveOutlineItem('b', -1);
      expect(useResearchWorkspaceStore.getState().outline.map((i) => i.id)).toEqual(['b', 'a']);

      useResearchWorkspaceStore.getState().moveOutlineItem('b', -1);
      expect(useResearchWorkspaceStore.getState().outline.map((i) => i.id)).toEqual(['b', 'a']);

      useResearchWorkspaceStore.getState().moveOutlineItem('a', 1);
      expect(useResearchWorkspaceStore.getState().outline.map((i) => i.id)).toEqual(['b', 'a']);
    });
  });

  describe('规划大纲持久化', () => {
    it('openProject 恢复后端持久化的大纲', async () => {
      mockPipeline.get.mockResolvedValue(makeState());
      mockPipeline.getPlanningOutline.mockResolvedValue({
        project_id: 'project-1',
        items: [{ id: 'a', title: '引言', level: 1 }],
        updated_at: '2026-12-18T00:00:00+00:00',
      });

      await useResearchWorkspaceStore.getState().openProject('project-1');

      expect(mockPipeline.getPlanningOutline).toHaveBeenCalledWith('project-1');
      expect(useResearchWorkspaceStore.getState().outline).toEqual([
        { id: 'a', title: '引言', level: 1 },
      ]);
    });

    it('openProject 装载大纲失败时 fail-open 为空大纲', async () => {
      mockPipeline.get.mockResolvedValue(makeState());
      mockPipeline.getPlanningOutline.mockRejectedValue(new Error('boom'));

      await useResearchWorkspaceStore.getState().openProject('project-1');

      expect(useResearchWorkspaceStore.getState().outline).toEqual([]);
      expect(useResearchWorkspaceStore.getState().error).toBeNull();
    });

    it('大纲编辑防抖保存（连续编辑只发一次 PUT）', async () => {
      vi.useFakeTimers();
      try {
        useResearchWorkspaceStore.setState({ activeProjectId: 'project-1', outline: [] });
        const store = useResearchWorkspaceStore.getState();
        store.addOutlineItem('引言', 1);
        store.addOutlineItem('方法', 2);
        expect(mockPipeline.savePlanningOutline).not.toHaveBeenCalled();

        await vi.advanceTimersByTimeAsync(300);

        expect(mockPipeline.savePlanningOutline).toHaveBeenCalledTimes(1);
        const call = mockPipeline.savePlanningOutline.mock.calls[0];
        expect(call[0]).toBe('project-1');
        const items = call[1] as Array<{ title: string; level: number }>;
        expect(items.map((item) => item.title)).toEqual(['引言', '方法']);
      } finally {
        vi.useRealTimers();
      }
    });

    it('大纲保存失败写 error，后续保存成功清除错误', async () => {
      vi.useFakeTimers();
      try {
        mockPipeline.savePlanningOutline.mockRejectedValueOnce(new Error('保存失败'));
        useResearchWorkspaceStore.setState({ activeProjectId: 'project-1', outline: [] });
        useResearchWorkspaceStore.getState().addOutlineItem('引言', 1);

        await vi.advanceTimersByTimeAsync(300);
        await Promise.resolve();

        expect(useResearchWorkspaceStore.getState().outline).toHaveLength(1);
        expect(useResearchWorkspaceStore.getState().error).toBe('保存失败');

        useResearchWorkspaceStore.getState().addOutlineItem('方法', 2);
        await vi.advanceTimersByTimeAsync(300);
        await Promise.resolve();
        expect(useResearchWorkspaceStore.getState().error).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });

    it('无激活项目时编辑大纲不发保存请求', async () => {
      vi.useFakeTimers();
      try {
        useResearchWorkspaceStore.setState({ activeProjectId: null, outline: [] });
        useResearchWorkspaceStore.getState().addOutlineItem('引言', 1);
        await vi.advanceTimersByTimeAsync(400);
        expect(mockPipeline.savePlanningOutline).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    });

    it('切换项目不丢弃上一项目的待发保存', async () => {
      vi.useFakeTimers();
      try {
        useResearchWorkspaceStore.setState({ activeProjectId: 'pA', outline: [] });
        useResearchWorkspaceStore.getState().addOutlineItem('A节', 1);
        useResearchWorkspaceStore.setState({ activeProjectId: 'pB', outline: [] });
        useResearchWorkspaceStore.getState().addOutlineItem('B节', 1);

        await vi.advanceTimersByTimeAsync(300);

        const projectIds = mockPipeline.savePlanningOutline.mock.calls
          .map((call) => call[0])
          .sort();
        expect(projectIds).toEqual(['pA', 'pB']);
        const pACall = mockPipeline.savePlanningOutline.mock.calls.find((call) => call[0] === 'pA');
        expect((pACall?.[1] as Array<{ title: string }>).map((item) => item.title)).toEqual([
          'A节',
        ]);
      } finally {
        vi.useRealTimers();
      }
    });

    it('openProject 前先 flush 同项目待发保存', async () => {
      vi.useFakeTimers();
      try {
        useResearchWorkspaceStore.setState({ activeProjectId: 'project-1', outline: [] });
        useResearchWorkspaceStore.getState().addOutlineItem('待存节', 1);

        const order: string[] = [];
        mockPipeline.savePlanningOutline.mockImplementation(async () => {
          order.push('save');
          return {
            project_id: 'project-1',
            items: [],
            updated_at: '2026-12-18T00:00:00+00:00',
          };
        });
        mockPipeline.getPlanningOutline.mockImplementation(async () => {
          order.push('load');
          return {
            project_id: 'project-1',
            items: [{ id: 'a', title: '待存节', level: 1 as const }],
            updated_at: '2026-12-18T00:00:00+00:00',
          };
        });
        mockPipeline.get.mockResolvedValue(makeState());

        await useResearchWorkspaceStore.getState().openProject('project-1');

        expect(order).toEqual(['save', 'load']);
        const savedItems = mockPipeline.savePlanningOutline.mock.calls[0][1] as Array<{
          title: string;
        }>;
        expect(savedItems[0].title).toBe('待存节');
      } finally {
        vi.useRealTimers();
      }
    });

    it('装载大纲晚到且有本地编辑时不覆盖本地大纲', async () => {
      vi.useFakeTimers();
      try {
        mockPipeline.get.mockResolvedValue(makeState());
        let resolveOutline:
          | ((value: {
              project_id: string;
              items: Array<{ id: string; title: string; level: 1 | 2 | 3 }>;
              updated_at: string | null;
            }) => void)
          | undefined;
        mockPipeline.getPlanningOutline.mockImplementation(
          () =>
            new Promise((resolve) => {
              resolveOutline = resolve;
            }),
        );

        const promise = useResearchWorkspaceStore.getState().openProject('project-1');
        for (let i = 0; i < 6; i += 1) {
          await Promise.resolve();
        }
        expect(resolveOutline).toBeDefined();

        useResearchWorkspaceStore.getState().addOutlineItem('本地新节', 1);
        resolveOutline?.({
          project_id: 'project-1',
          items: [{ id: 'srv', title: '服务端旧节', level: 1 }],
          updated_at: null,
        });
        await promise;

        expect(useResearchWorkspaceStore.getState().outline.map((item) => item.title)).toEqual([
          '本地新节',
        ]);
      } finally {
        vi.useRealTimers();
      }
    });
  });

  describe('阶段间共享态', () => {
    it('setDraft 更新稿件', () => {
      useResearchWorkspaceStore.getState().setDraft('# 标题');
      expect(useResearchWorkspaceStore.getState().draft).toBe('# 标题');
    });

    it('setPeerReviewReport / setRevisionSession 可写入与清空', () => {
      const report = {
        project_id: 'project-1',
        paper_title: '论文',
        decision: 'minor',
        rationale: '理由',
        roadmap: [],
        reviewer_reports: [],
        created_at: '2026-12-04T00:00:00Z',
      };
      useResearchWorkspaceStore.getState().setPeerReviewReport(report);
      expect(useResearchWorkspaceStore.getState().peerReviewReport).toEqual(report);

      useResearchWorkspaceStore.getState().setPeerReviewReport(null);
      expect(useResearchWorkspaceStore.getState().peerReviewReport).toBeNull();

      const session = {
        id: 's1',
        project_id: 'project-1',
        paper_title: '论文',
        status: 'active',
        current_round: 1,
        max_rounds: 2,
        roadmap: [],
        turns: [],
        rounds: [],
        created_at: '2026-12-04T00:00:00Z',
        updated_at: '2026-12-04T00:00:00Z',
      };
      useResearchWorkspaceStore.getState().setRevisionSession(session);
      expect(useResearchWorkspaceStore.getState().revisionSession).toEqual(session);
    });
  });

  describe('reopenStage / resetPipeline', () => {
    it('reopenStage 调用 API 并清空 viewingStage', async () => {
      const next = makeState({ current_stage: 'writing' });
      mockPipeline.reopen.mockResolvedValue(next);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        viewingStage: 'writing',
      });

      await useResearchWorkspaceStore.getState().reopenStage('writing', '补写');

      expect(mockPipeline.reopen).toHaveBeenCalledWith('project-1', 'writing', '补写');
      const store = useResearchWorkspaceStore.getState();
      expect(store.pipelineState).toEqual(next);
      expect(store.viewingStage).toBeNull();
      expect(store.loading).toBe(false);
    });

    it('reopenStage 失败记录错误', async () => {
      mockPipeline.reopen.mockRejectedValue(new Error('不能向前跳转'));
      useResearchWorkspaceStore.setState({ activeProjectId: 'project-1' });

      await useResearchWorkspaceStore.getState().reopenStage('review');

      expect(useResearchWorkspaceStore.getState().error).toBe('不能向前跳转');
      expect(useResearchWorkspaceStore.getState().loading).toBe(false);
    });

    it('resetPipeline 调用 API 并清理 run 级缓存', async () => {
      const next = makeState({ current_stage: 'ideation' });
      mockPipeline.reset.mockResolvedValue(next);
      useResearchWorkspaceStore.setState({
        activeProjectId: 'project-1',
        viewingStage: 'review',
        draft: '保留稿',
        peerReviewReport: {} as never,
        revisionSession: {} as never,
      });

      await useResearchWorkspaceStore.getState().resetPipeline('ideation');

      expect(mockPipeline.reset).toHaveBeenCalledWith('project-1', 'ideation');
      const store = useResearchWorkspaceStore.getState();
      expect(store.pipelineState).toEqual(next);
      expect(store.viewingStage).toBeNull();
      expect(store.peerReviewReport).toBeNull();
      expect(store.revisionSession).toBeNull();
      expect(store.draft).toBe('保留稿');
    });
  });
});

describe('jumpStage / completePipeline', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useResearchWorkspaceStore.setState({
      activeProjectId: 'project-1',
      pipelineState: makeState(),
      viewingStage: null,
      loading: false,
      error: null,
    });
  });

  it('jumpStage 调用 jump API 并清空 viewingStage', async () => {
    const next = makeState({ current_stage: 'writing' });
    mockPipeline.jump.mockResolvedValue(next);
    useResearchWorkspaceStore.setState({ viewingStage: 'ideation' });

    await useResearchWorkspaceStore.getState().jumpStage('revision', '已有初稿');

    expect(mockPipeline.jump).toHaveBeenCalledWith('project-1', 'revision', '已有初稿');
    const state = useResearchWorkspaceStore.getState();
    expect(state.pipelineState?.current_stage).toBe('writing');
    expect(state.viewingStage).toBeNull();
    expect(state.loading).toBe(false);
  });

  it('jumpStage 失败写 error', async () => {
    mockPipeline.jump.mockRejectedValue(new Error('只能向前跳转'));
    await useResearchWorkspaceStore.getState().jumpStage('planning');
    expect(useResearchWorkspaceStore.getState().error).toBe('只能向前跳转');
    expect(useResearchWorkspaceStore.getState().loading).toBe(false);
  });

  it('completePipeline 调用 complete API 并置 completed 状态', async () => {
    const done = makeState({ status: 'completed' });
    mockPipeline.complete.mockResolvedValue(done);

    await useResearchWorkspaceStore.getState().completePipeline();

    expect(mockPipeline.complete).toHaveBeenCalledWith('project-1');
    expect(useResearchWorkspaceStore.getState().pipelineState?.status).toBe('completed');
  });

  it('completePipeline 失败写 error', async () => {
    mockPipeline.complete.mockRejectedValue(new Error('流水线未初始化'));
    await useResearchWorkspaceStore.getState().completePipeline();
    expect(useResearchWorkspaceStore.getState().error).toBe('流水线未初始化');
  });
});
