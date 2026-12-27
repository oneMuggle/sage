/**
 * Research Workspace 全局状态。
 *
 * 管理当前打开的科研项目、流水线阶段、UI 面板状态。
 * 流水线状态持久化在后端 SQLite（backend/research_pipeline/store.py），
 * 规划大纲按项目落盘（GET/PUT /research-pipeline/{id}/planning-outline，
 * 打开项目时装载、编辑后防抖保存）；draft 本地草稿仍为内存态。
 */

import { create } from 'zustand';

import { projectApi, type ProjectMaterial } from '../../shared/api/projectApi';
import { researchPipelineApi } from '../../shared/api/researchPipelineApi';

import { AUTO_ADVANCE_AWARENESS_GUARD, MANDATORY_STAGES } from './stageRules';
import type {
  CheckpointView,
  PassportBoundaryView,
  PassportExportView,
  PassportResumeView,
  PeerReviewReport,
  PipelineStageValue,
  PipelineStateView,
  RevisionSession,
} from './types';

/** 大纲节点（按项目持久化到后端；见 openProject / 大纲 actions 的防抖保存）。 */
export interface OutlineItem {
  id: string;
  title: string;
  level: 1 | 2 | 3;
}

interface ResearchWorkspaceState {
  /** 当前激活的项目 ID（null = 未选中） */
  activeProjectId: string | null;
  /** 后端流水线状态快照 */
  pipelineState: PipelineStateView | null;
  /** 左侧 SourcePanel 是否打开 */
  sourcePanelOpen: boolean;
  /** 手动指定查看的阶段（null = 跟随 current_stage） */
  viewingStage: PipelineStageValue | null;
  /** 加载中状态 */
  loading: boolean;
  /** 错误消息 */
  error: string | null;

  /** 项目资料（文献库）缓存 */
  materials: ProjectMaterial[];
  materialsLoading: boolean;
  materialsError: string | null;
  /** 章节大纲（按项目持久化；打开项目时从后端装载） */
  outline: OutlineItem[];
  /** 稿件草稿（本地态） */
  draft: string;
  /** 最近一次模拟审稿报告（阶段间共享） */
  peerReviewReport: PeerReviewReport | null;
  /** 当前修订会话 */
  revisionSession: RevisionSession | null;

  /** 护照账本缓存（边界 + 续接审计轨迹） */
  passportBoundaries: PassportBoundaryView[];
  passportBoundariesLoading: boolean;
  passportExporting: boolean;
  passportResuming: boolean;
  passportError: string | null;
  /** 最近一次导出的快照（行内显示 hash + 路径） */
  lastPassportExport: PassportExportView | null;
  /** 最近一次续接结果（含产物核验结论） */
  lastPassportResume: PassportResumeView | null;

  /** 打开项目：调后端 /init，拉取初始状态 */
  openProject: (projectId: string, startStage?: PipelineStageValue) => Promise<void>;
  /** 推进阶段 */
  advanceStage: (options?: {
    targetStage?: string;
    decision?: string;
    integrityPassed?: boolean;
  }) => Promise<void>;
  /** 确认当前阶段 checkpoint 并推进（confirm → advance 两步） */
  completeStageAndAdvance: (options?: {
    decision?: string;
    note?: string;
    integrityPassed?: boolean;
  }) => Promise<void>;
  /** 跳过当前阶段 checkpoint（需理由）并推进 */
  skipStageAndAdvance: (reason: string) => Promise<void>;
  /** 回到已到达的某阶段重做（向后或原地；追加新 checkpoint） */
  reopenStage: (targetStage: PipelineStageValue, reason?: string) => Promise<void>;
  /** 向前跳转（换入口继续；强制阶段落点由后端钳制） */
  jumpStage: (targetStage: PipelineStageValue, reason?: string) => Promise<void>;
  /** 阶段性收尾（任意阶段置 completed；reopen 可重新激活） */
  completePipeline: () => Promise<void>;
  /** 开关信任模式（非强制阶段推进时自动确认；连续 4 次后插回显式确认） */
  setAutoAdvance: (enabled: boolean) => Promise<void>;
  /** 重置流水线（可选起始阶段；保留产物/护照/写作会话） */
  resetPipeline: (startStage?: PipelineStageValue) => Promise<void>;
  /** 刷新当前状态 */
  refreshState: () => Promise<void>;
  /** 手动切换查看阶段 */
  setViewingStage: (stage: PipelineStageValue | null) => void;
  /** 切换 SourcePanel */
  toggleSourcePanel: () => void;
  /** 关闭工作区（回到聊天） */
  closeWorkspace: () => void;

  /** 导出护照快照（边界账本追加一条 boundary 条目） */
  exportPassport: (options?: { exportDir?: string }) => Promise<void>;
  /** 刷新护照账本 */
  refreshBoundaries: () => Promise<void>;
  /** 从护照快照续接（hash 或 passportPath 二选一），成功后刷新流水线状态 */
  resumeFromPassport: (options: {
    hash?: string;
    passportPath?: string;
    force?: boolean;
    note?: string;
  }) => Promise<void>;

  /** 拉取当前项目资料 */
  loadMaterials: () => Promise<void>;
  /** 切换单条资料注入开关 */
  setMaterialEnabled: (materialId: string, enabled: boolean) => Promise<void>;
  /** 添加粘贴文本资料 */
  addMaterial: (content: string) => Promise<void>;
  /** 删除资料 */
  removeMaterial: (materialId: string) => Promise<void>;

  addOutlineItem: (title: string, level: 1 | 2 | 3) => void;
  updateOutlineItem: (id: string, title: string) => void;
  removeOutlineItem: (id: string) => void;
  moveOutlineItem: (id: string, direction: -1 | 1) => void;
  setDraft: (content: string) => void;
  setPeerReviewReport: (report: PeerReviewReport | null) => void;
  setRevisionSession: (session: RevisionSession | null) => void;
}

/** 大纲自动保存防抖（ms）：连续编辑合并为一次 PUT。 */
const OUTLINE_SAVE_DEBOUNCE_MS = 300;

export const useResearchWorkspaceStore = create<ResearchWorkspaceState>((set, get) => {
  // 大纲本地编辑版本号：装载结果晚到且期间发生过本地编辑/项目重置时丢弃过期结果。
  let outlineRevision = 0;
  // 记录当前 error 是否由大纲保存失败写入（保存成功后只清理此类错误）。
  let outlineErrorActive = false;
  // 按项目维护待发保存：切换项目不清掉别的项目的待发 PUT。
  const pendingOutlineSaves = new Map<
    string,
    { timer: ReturnType<typeof setTimeout>; outline: OutlineItem[] }
  >();

  const flushOutlineSave = async (projectId: string) => {
    const pending = pendingOutlineSaves.get(projectId);
    if (!pending) return;
    clearTimeout(pending.timer);
    pendingOutlineSaves.delete(projectId);
    try {
      await researchPipelineApi.savePlanningOutline(projectId, pending.outline);
      if (outlineErrorActive) {
        outlineErrorActive = false;
        if (get().activeProjectId === projectId) set({ error: null });
      }
    } catch (err) {
      outlineErrorActive = true;
      if (get().activeProjectId === projectId) {
        set({ error: err instanceof Error ? err.message : '大纲保存失败' });
      }
    }
  };

  const persistOutlineSoon = (projectId: string, outline: OutlineItem[]) => {
    const existing = pendingOutlineSaves.get(projectId);
    if (existing) clearTimeout(existing.timer);
    const timer = setTimeout(() => {
      void flushOutlineSave(projectId);
    }, OUTLINE_SAVE_DEBOUNCE_MS);
    pendingOutlineSaves.set(projectId, { timer, outline });
  };

  const loadOutline = async (projectId: string) => {
    const startRevision = outlineRevision;
    try {
      const result = await researchPipelineApi.getPlanningOutline(projectId);
      if (get().activeProjectId !== projectId || outlineRevision !== startRevision) {
        return; // 期间已切换项目或发生本地编辑：丢弃过期装载结果
      }
      set({ outline: result.items ?? [] });
    } catch {
      // 装载失败 fail-open：保留空态，仍可本地编辑并重新保存。
    }
  };

  return {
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
    passportBoundaries: [],
    passportBoundariesLoading: false,
    passportExporting: false,
    passportResuming: false,
    passportError: null,
    lastPassportExport: null,
    lastPassportResume: null,

    openProject: async (projectId: string, startStage?: PipelineStageValue) => {
      set({
        loading: true,
        error: null,
        activeProjectId: projectId,
        viewingStage: null,
        materials: [],
        materialsError: null,
        outline: [],
        draft: '',
        peerReviewReport: null,
        revisionSession: null,
        passportBoundaries: [],
        passportError: null,
        lastPassportExport: null,
        lastPassportResume: null,
      });
      outlineRevision += 1;
      // 同项目重新打开：先把上一轮待发保存落盘，避免慢装载覆盖新编辑。
      await flushOutlineSave(projectId);
      try {
        const state = await researchPipelineApi.get(projectId);
        set({ pipelineState: state });
        await loadOutline(projectId);
        set({ loading: false });
      } catch {
        try {
          const state = startStage
            ? await researchPipelineApi.init(projectId, startStage)
            : await researchPipelineApi.init(projectId);
          set({ pipelineState: state });
          await loadOutline(projectId);
          set({ loading: false });
        } catch (initError) {
          const message = initError instanceof Error ? initError.message : '初始化失败';
          set({ error: message, loading: false });
        }
      }
    },

    advanceStage: async (options) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      try {
        const state = await researchPipelineApi.advance(activeProjectId, options);
        set({ pipelineState: state, viewingStage: null, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '推进失败';
        set({ error: message, loading: false });
      }
    },

    completeStageAndAdvance: async (options) => {
      const { activeProjectId, pipelineState } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      let confirmedState: PipelineStateView | null = null;
      try {
        const pending = findPendingCheckpoint(pipelineState);
        // 信任模式快路径：非强制阶段自动确认（后端 advance 自动确认并记 provenance），
        // 跳过 confirmCheckpoint 调用；强制阶段或 awareness guard 命中时仍走显式确认。
        const canAutoAdvance =
          pending !== null &&
          pipelineState?.auto_advance === true &&
          !MANDATORY_STAGES.has(pipelineState.current_stage) &&
          (pipelineState.auto_advance_streak ?? 0) < AUTO_ADVANCE_AWARENESS_GUARD &&
          // 带备注的确认必须走显式 confirm 落库（自动确认无 note 通道，避免静默丢弃）
          !options?.note;
        if (pending && !canAutoAdvance) {
          confirmedState = await researchPipelineApi.confirmCheckpoint(
            activeProjectId,
            pending.id,
            {
              decision: options?.decision,
              note: options?.note,
            },
          );
          set({ pipelineState: confirmedState });
        }
        const state = await researchPipelineApi.advance(activeProjectId, {
          decision: options?.decision,
          integrityPassed: options?.integrityPassed,
        });
        set({ pipelineState: state, viewingStage: null, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '推进失败';
        // confirm 成功但 advance 失败时保留已确认状态，门禁条可重试推进。
        set({ error: message, loading: false });
      }
    },

    skipStageAndAdvance: async (reason) => {
      const { activeProjectId, pipelineState } = get();
      if (!activeProjectId) return;
      const pending = findPendingCheckpoint(pipelineState);
      if (!pending) {
        set({ error: '当前阶段没有待确认的检查点，可直接推进' });
        return;
      }
      if (!reason.trim() && pipelineState?.auto_advance !== true) {
        set({ error: '跳过阶段必须填写理由' });
        return;
      }
      set({ loading: true, error: null });
      try {
        const skipped = await researchPipelineApi.skipCheckpoint(
          activeProjectId,
          pending.id,
          reason.trim(),
        );
        set({ pipelineState: skipped });
        const state = await researchPipelineApi.advance(activeProjectId);
        set({ pipelineState: state, viewingStage: null, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '跳过失败';
        set({ error: message, loading: false });
      }
    },

    reopenStage: async (targetStage, reason) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      try {
        const state = await researchPipelineApi.reopen(activeProjectId, targetStage, reason);
        set({ pipelineState: state, viewingStage: null, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '回退阶段失败';
        set({ error: message, loading: false });
      }
    },

    jumpStage: async (targetStage, reason) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      try {
        const state = await researchPipelineApi.jump(activeProjectId, targetStage, reason);
        set({ pipelineState: state, viewingStage: null, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '跳转阶段失败';
        set({ error: message, loading: false });
      }
    },

    completePipeline: async () => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      try {
        const state = await researchPipelineApi.complete(activeProjectId);
        set({ pipelineState: state, viewingStage: null, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '收尾失败';
        set({ error: message, loading: false });
      }
    },

    setAutoAdvance: async (enabled) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      try {
        const state = await researchPipelineApi.autoAdvance(activeProjectId, enabled);
        set({ pipelineState: state, loading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '切换自动推进失败';
        set({ error: message, loading: false });
      }
    },

    resetPipeline: async (startStage) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true, error: null });
      try {
        const state = await researchPipelineApi.reset(activeProjectId, startStage);
        set({
          pipelineState: state,
          viewingStage: null,
          peerReviewReport: null,
          revisionSession: null,
          loading: false,
        });
      } catch (err) {
        const message = err instanceof Error ? err.message : '重置流水线失败';
        set({ error: message, loading: false });
      }
    },

    refreshState: async () => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ loading: true });
      try {
        const state = await researchPipelineApi.get(activeProjectId);
        set({ pipelineState: state, loading: false });
      } catch {
        set({ loading: false });
      }
    },

    setViewingStage: (stage) => set({ viewingStage: stage }),

    toggleSourcePanel: () => set((prev) => ({ sourcePanelOpen: !prev.sourcePanelOpen })),

    closeWorkspace: () => {
      const activeId = get().activeProjectId;
      if (activeId) void flushOutlineSave(activeId);
      outlineRevision += 1;
      set({
        activeProjectId: null,
        pipelineState: null,
        viewingStage: null,
        error: null,
        materials: [],
        materialsError: null,
        outline: [],
        draft: '',
        peerReviewReport: null,
        revisionSession: null,
        passportBoundaries: [],
        passportError: null,
        lastPassportExport: null,
        lastPassportResume: null,
      });
    },

    exportPassport: async (options) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ passportExporting: true, passportError: null });
      try {
        const result = await researchPipelineApi.exportPassport(activeProjectId, options);
        set({ lastPassportExport: result, passportExporting: false });
        await get().refreshBoundaries();
      } catch (err) {
        const message = err instanceof Error ? err.message : '导出护照失败';
        set({ passportError: message, passportExporting: false });
      }
    },

    refreshBoundaries: async () => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ passportBoundariesLoading: true, passportError: null });
      try {
        const result = await researchPipelineApi.listBoundaries(activeProjectId);
        set({ passportBoundaries: result.entries, passportBoundariesLoading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '加载护照账本失败';
        set({ passportError: message, passportBoundariesLoading: false });
      }
    },

    resumeFromPassport: async (options) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ passportResuming: true, passportError: null });
      try {
        const result = await researchPipelineApi.resumePassport(activeProjectId, options);
        const state = await researchPipelineApi.get(activeProjectId);
        set({
          lastPassportResume: result,
          pipelineState: state,
          viewingStage: null,
          passportResuming: false,
        });
        await get().refreshBoundaries();
      } catch (err) {
        const message = err instanceof Error ? err.message : '续接失败';
        set({ passportError: message, passportResuming: false });
      }
    },

    loadMaterials: async () => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set({ materialsLoading: true, materialsError: null });
      try {
        const materials = await projectApi.listMaterials(activeProjectId);
        set({ materials, materialsLoading: false });
      } catch (err) {
        const message = err instanceof Error ? err.message : '加载文献失败';
        set({ materialsError: message, materialsLoading: false });
      }
    },

    setMaterialEnabled: async (materialId, enabled) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      set((prev) => ({
        materials: prev.materials.map((m) => (m.id === materialId ? { ...m, enabled } : m)),
      }));
      try {
        const updated = await projectApi.updateMaterial(activeProjectId, materialId, { enabled });
        set((prev) => ({
          materials: prev.materials.map((m) => (m.id === updated.id ? updated : m)),
        }));
      } catch (err) {
        const message = err instanceof Error ? err.message : '更新文献状态失败';
        set((prev) => ({
          materials: prev.materials.map((m) =>
            m.id === materialId ? { ...m, enabled: !enabled } : m,
          ),
          materialsError: message,
        }));
      }
    },

    addMaterial: async (content) => {
      const { activeProjectId } = get();
      if (!activeProjectId || !content.trim()) return;
      try {
        const material = await projectApi.addMaterial(activeProjectId, { content: content.trim() });
        set((prev) => ({
          materials: prev.materials.some((m) => m.id === material.id)
            ? prev.materials
            : [...prev.materials, material],
        }));
      } catch (err) {
        const message = err instanceof Error ? err.message : '添加文献失败';
        set({ materialsError: message });
      }
    },

    removeMaterial: async (materialId) => {
      const { activeProjectId } = get();
      if (!activeProjectId) return;
      try {
        await projectApi.removeMaterial(activeProjectId, materialId);
        set((prev) => ({ materials: prev.materials.filter((m) => m.id !== materialId) }));
      } catch (err) {
        const message = err instanceof Error ? err.message : '删除文献失败';
        set({ materialsError: message });
      }
    },

    addOutlineItem: (title, level) => {
      outlineRevision += 1;
      set((prev) => ({
        outline: [...prev.outline, { id: crypto.randomUUID(), title: title.trim(), level }],
      }));
      const { activeProjectId, outline } = get();
      if (activeProjectId) persistOutlineSoon(activeProjectId, outline);
    },

    updateOutlineItem: (id, title) => {
      outlineRevision += 1;
      set((prev) => ({
        outline: prev.outline.map((item) => (item.id === id ? { ...item, title } : item)),
      }));
      const { activeProjectId, outline } = get();
      if (activeProjectId) persistOutlineSoon(activeProjectId, outline);
    },

    removeOutlineItem: (id) => {
      outlineRevision += 1;
      set((prev) => ({ outline: prev.outline.filter((item) => item.id !== id) }));
      const { activeProjectId, outline } = get();
      if (activeProjectId) persistOutlineSoon(activeProjectId, outline);
    },

    moveOutlineItem: (id, direction) => {
      const before = get().outline;
      set((prev) => {
        const index = prev.outline.findIndex((item) => item.id === id);
        const target = index + direction;
        if (index < 0 || target < 0 || target >= prev.outline.length) return prev;
        const outline = [...prev.outline];
        [outline[index], outline[target]] = [outline[target], outline[index]];
        return { outline };
      });
      const after = get().outline;
      if (after === before) return;
      outlineRevision += 1;
      const { activeProjectId } = get();
      if (activeProjectId) persistOutlineSoon(activeProjectId, after);
    },

    setDraft: (content) => set({ draft: content }),

    setPeerReviewReport: (report) => set({ peerReviewReport: report }),

    setRevisionSession: (session) => set({ revisionSession: session }),
  };
});

/** 当前阶段最近的 pending checkpoint（无则 null）。 */
export function findPendingCheckpoint(state: PipelineStateView | null): CheckpointView | null {
  if (!state) return null;
  const current = state.checkpoints.filter((cp) => cp.stage === state.current_stage);
  if (current.length === 0) return null;
  const latest = current[current.length - 1];
  return latest.status === 'pending' ? latest : null;
}
