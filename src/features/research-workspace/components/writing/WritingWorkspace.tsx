/**
 * 分节写作工作台（后端模式）。
 *
 * 流程：创建会话（需 RQ Brief + 文献护照）→ 生成/确认大纲 → 逐节生成/编辑/确认
 * （引用核验徽标）→ 汇编成稿并预览。
 * 会话状态通过 onStatusChange 上报给 WritingStage 的 StageGateBar。
 */

import { useCallback, useEffect, useState } from 'react';

import { researchPipelineApi } from '../../../../shared/api/researchPipelineApi';
import {
  researchWritingApi,
  type WritingSectionStateView,
  type WritingSessionView,
} from '../../../../shared/api/researchWritingApi';
import { Markdown } from '../../../../widgets/markdown/Markdown';
import { useIdeationStore } from '../../../research-ideation/ideationStore';
import { useResearchWorkspaceStore } from '../../researchWorkspaceStore';

import { BilingualAbstractPanel } from './BilingualAbstractPanel';
import { StyleCalibrationPanel } from './StyleCalibrationPanel';

const STATUS_LABEL: Record<string, string> = {
  drafting: '会话已建，待生成大纲',
  outlined: '大纲待确认',
  writing: '分节写作中',
  assembled: '已汇编',
};

const SECTION_STATUS_LABEL: Record<string, string> = {
  pending: '未生成',
  drafting: '生成中',
  drafted: '待确认',
  reviewed: '已确认',
  final: '定稿',
};

const QUALITY_KIND_LABEL: Record<string, string> = {
  throat_clearing: '铺垫开场',
  vague_term: '空泛用词',
  meta_commentary: '元话语',
  uncited_strong_claim: '强断言缺引用',
  material_gap: '材料缺口',
};

interface WritingWorkspaceProps {
  workspacePath: string;
  projectId: string;
  onStatusChange: (status: string | null) => void;
}

interface VerificationView {
  ok?: boolean;
  unknown_keys?: string[];
  min_sources_ok?: boolean;
}

export function WritingWorkspace({
  workspacePath,
  projectId,
  onStatusChange,
}: WritingWorkspaceProps) {
  const ideationSessionId = useIdeationStore((s) => s.sessionId);
  const [session, setSession] = useState<WritingSessionView | null>(null);
  const [passportPath, setPassportPath] = useState<string | null>(null);
  const [sectionDrafts, setSectionDrafts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const applySession = useCallback(
    (next: WritingSessionView) => {
      setSession(next);
      onStatusChange(next.status);
      setSectionDrafts(
        Object.fromEntries(next.sections.map((section) => [section.section_id, section.content])),
      );
      // 后端写作稿是下游阶段（完整性/审稿/修订/定稿）的稿源：
      // store 为空时（刷新/重开项目）从已汇编会话补种，避免下游读到空稿。
      const store = useResearchWorkspaceStore.getState();
      if (next.draft.trim() && !store.draft.trim()) {
        store.setDraft(next.draft);
      }
    },
    [onStatusChange],
  );

  useEffect(() => {
    let cancelled = false;
    setSession(null);
    onStatusChange(null);
    setError(null);
    (async () => {
      const results = await Promise.allSettled([
        researchWritingApi.listSessions(workspacePath),
        researchPipelineApi.listArtifacts(projectId),
      ]);
      if (cancelled) return;
      const [sessionsResult, artifactsResult] = results;
      if (artifactsResult.status === 'fulfilled') {
        const passport = artifactsResult.value.artifacts.find(
          (artifact) => artifact.kind === 'passport',
        );
        if (passport?.path) {
          setPassportPath(passport.path.replace(/\.zip$/i, ''));
        }
      }
      if (sessionsResult.status === 'fulfilled' && sessionsResult.value.length > 0) {
        applySession(sessionsResult.value[0]);
      } else if (sessionsResult.status === 'rejected') {
        setError(
          sessionsResult.reason instanceof Error
            ? sessionsResult.reason.message
            : '加载写作会话失败',
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [workspacePath, projectId, applySession, onStatusChange]);

  const run = async (fn: () => Promise<WritingSessionView>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      applySession(await fn());
    } catch (err) {
      setError(err instanceof Error ? err.message : '写作操作失败');
    } finally {
      setBusy(false);
    }
  };

  // 风格校准与章节正文无关：只合并 style_profile，保留章节编辑框中未保存的草稿。
  const runStyleProfile = async (fn: () => Promise<WritingSessionView>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const next = await fn();
      setSession((prev) =>
        prev
          ? {
              ...prev,
              style_profile: next.style_profile ?? null,
              updated_at: next.updated_at,
            }
          : next,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : '写作操作失败');
    } finally {
      setBusy(false);
    }
  };

  const handleCreate = () =>
    run(async () => {
      if (!ideationSessionId || !passportPath) {
        throw new Error('需要先完成构思（RQ Brief）并在文献阶段生成护照');
      }
      return researchWritingApi.createSession({
        ideationSessionId,
        passportDir: passportPath,
        workspacePath,
        workspaceId: projectId,
      });
    });

  const handleGenerateOutline = () => {
    if (!session) return;
    void run(() => researchWritingApi.generateOutline(session.id));
  };

  const handleConfirmOutline = () => {
    if (!session) return;
    void run(() => researchWritingApi.confirmOutline(session.id));
  };

  const handleGenerateSection = (sectionId: string) => {
    if (!session) return;
    void run(async () => {
      const section = await researchWritingApi.generateSection(session.id, sectionId);
      setSectionDrafts((prev) => ({ ...prev, [section.section_id]: section.content }));
      return researchWritingApi.getSession(session.id);
    });
  };

  const handleSaveSection = (sectionId: string) => {
    if (!session) return;
    const content = sectionDrafts[sectionId] ?? '';
    void run(async () => {
      await researchWritingApi.saveSection(session.id, sectionId, content);
      return researchWritingApi.getSession(session.id);
    });
  };

  const handleConfirmSection = (sectionId: string) => {
    if (!session) return;
    void run(async () => {
      await researchWritingApi.confirmSection(session.id, sectionId);
      return researchWritingApi.getSession(session.id);
    });
  };

  const handleAssemble = () => {
    if (!session) return;
    void run(async () => {
      const next = await researchWritingApi.assemble(session.id);
      // 汇编即当前稿：显式覆盖 store.draft（修订阶段仍可继续覆盖）。
      useResearchWorkspaceStore.getState().setDraft(next.draft);
      return next;
    });
  };

  const canCreate = Boolean(ideationSessionId && passportPath);
  const allConfirmed =
    session !== null &&
    session.sections.length > 0 &&
    session.sections.every((section) => ['reviewed', 'final'].includes(section.status));

  return (
    <div className="flex-1 overflow-y-auto px-4 py-3">
      {error && (
        <p className="mb-3 rounded border border-error/30 bg-error/5 p-2 text-sm text-error">
          {error}
        </p>
      )}

      {!session ? (
        <div className="rounded border border-border bg-surface p-4">
          <h3 className="mb-2 text-sm font-medium text-text">创建写作会话</h3>
          <ul className="mb-3 space-y-1 text-xs text-text-muted">
            <li>{ideationSessionId ? '✓' : '✗'} 构思阶段 RQ Brief</li>
            <li>{passportPath ? `✓ 护照 ${passportPath}` : '✗ 文献阶段生成的护照'}</li>
          </ul>
          <button
            className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
            onClick={() => void handleCreate()}
            disabled={!canCreate || busy}
          >
            {busy ? '创建中...' : '创建写作会话'}
          </button>
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <div className="flex items-center gap-2 rounded border border-border bg-surface px-3 py-2">
            <span className="text-sm font-medium text-text">{session.title}</span>
            <span className="rounded bg-bg-hover px-1.5 py-0.5 text-xs text-text-muted">
              {STATUS_LABEL[session.status] ?? session.status}
            </span>
            {session.template_id && (
              <span className="text-xs text-text-muted">模板 {session.template_id}</span>
            )}
            <span className="ml-auto">
              {session.status === 'drafting' && (
                <button
                  className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
                  onClick={handleGenerateOutline}
                  disabled={busy}
                >
                  生成大纲
                </button>
              )}
              {session.status === 'outlined' && (
                <button
                  className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
                  onClick={handleConfirmOutline}
                  disabled={busy}
                >
                  确认大纲
                </button>
              )}
              {session.status === 'writing' && (
                <button
                  className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
                  onClick={handleAssemble}
                  disabled={busy || !allConfirmed}
                  title={allConfirmed ? '' : '所有章节确认后才能汇编'}
                >
                  汇编成稿
                </button>
              )}
            </span>
          </div>

          <StyleCalibrationPanel session={session} busy={busy} onApply={runStyleProfile} />

          {session.status === 'outlined' && session.outline && (
            <div className="rounded border border-border bg-surface p-3">
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-text-muted">
                大纲（{session.outline.sections.length} 节）
              </h3>
              <ul className="space-y-1">
                {session.outline.sections
                  .slice()
                  .sort((a, b) => a.order - b.order)
                  .map((section) => (
                    <li key={section.id} className="text-sm text-text">
                      {section.title}
                      <span className="ml-2 text-xs text-text-muted">
                        {section.source_keys.length} 篇引用
                      </span>
                    </li>
                  ))}
              </ul>
            </div>
          )}

          {session.status === 'writing' && (
            <div className="flex flex-col gap-3">
              {session.sections
                .slice()
                .sort((a, b) => a.position - b.position)
                .map((section) => (
                  <SectionCard
                    key={section.section_id}
                    section={section}
                    title={
                      session.outline?.sections.find((item) => item.id === section.section_id)
                        ?.title ?? section.section_id
                    }
                    draft={sectionDrafts[section.section_id] ?? ''}
                    busy={busy}
                    onDraftChange={(content) =>
                      setSectionDrafts((prev) => ({ ...prev, [section.section_id]: content }))
                    }
                    onGenerate={() => handleGenerateSection(section.section_id)}
                    onSave={() => handleSaveSection(section.section_id)}
                    onConfirm={() => handleConfirmSection(section.section_id)}
                  />
                ))}
            </div>
          )}

          {session.status === 'assembled' && (
            <div className="rounded border border-border bg-surface p-4">
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-text-muted">
                汇编草稿（{session.draft.length} 字符）
              </h3>
              {(session.material_gaps?.length ?? 0) > 0 && (
                <div className="mb-2 rounded border border-warning/30 bg-warning/10 p-2 text-xs text-warning">
                  仍有 {session.material_gaps?.length} 处材料缺口（[MATERIAL GAP]）待补齐：
                  <ul className="mt-1 list-disc pl-4">
                    {(session.material_gaps ?? []).map((gap, index) => (
                      <li key={index}>
                        {gap.note ? `【${gap.note}】` : ''}
                        {gap.snippet}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="max-h-[50vh] overflow-y-auto">
                <Markdown content={session.draft} tier="minimal" />
              </div>
            </div>
          )}

          {session.status === 'assembled' && (
            <BilingualAbstractPanel
              abstract={session.bilingual_abstract}
              busy={busy}
              onGenerate={() => {
                void run(() => researchWritingApi.generateBilingualAbstract(session.id));
              }}
            />
          )}
        </div>
      )}
    </div>
  );
}

interface SectionCardProps {
  section: WritingSectionStateView;
  title: string;
  draft: string;
  busy: boolean;
  onDraftChange: (content: string) => void;
  onGenerate: () => void;
  onSave: () => void;
  onConfirm: () => void;
}

function SectionCard({
  section,
  title,
  draft,
  busy,
  onDraftChange,
  onGenerate,
  onSave,
  onConfirm,
}: SectionCardProps) {
  const verification = (section.verification ?? null) as VerificationView | null;
  const qualityIssues = section.quality?.issues ?? [];
  const [showQuality, setShowQuality] = useState(false);
  const confirmed = ['reviewed', 'final'].includes(section.status);
  const citationOk = verification?.ok === true;
  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-sm font-medium text-text">{title}</span>
        <span className="rounded bg-bg-hover px-1.5 py-0.5 text-xs text-text-muted">
          {SECTION_STATUS_LABEL[section.status] ?? section.status}
        </span>
        <span className="text-xs text-text-muted">{section.word_count} 字</span>
        {verification && (
          <span className={`text-xs ${citationOk ? 'text-success' : 'text-error'}`}>
            {citationOk
              ? '引用核验通过'
              : `引用核验未通过${
                  verification.unknown_keys && verification.unknown_keys.length > 0
                    ? `（未知: ${verification.unknown_keys.join(', ')}）`
                    : '（引用数量不足）'
                }`}
          </span>
        )}
        {qualityIssues.length > 0 && (
          <button
            type="button"
            className="text-xs text-warning hover:underline"
            onClick={() => setShowQuality((prev) => !prev)}
            aria-expanded={showQuality}
            aria-controls={`quality-issues-${section.section_id}`}
          >
            写作质量提示（{qualityIssues.length}）
          </button>
        )}
      </div>
      {showQuality && qualityIssues.length > 0 && (
        <ul
          id={`quality-issues-${section.section_id}`}
          className="mb-2 space-y-1 rounded border border-warning/30 bg-warning/5 p-2 text-xs text-text-muted"
        >
          {qualityIssues.map((issue, index) => (
            <li key={`${issue.kind}-${issue.paragraph}-${index}`}>
              <span className="font-medium text-text">
                {QUALITY_KIND_LABEL[issue.kind] ?? issue.kind}
              </span>
              ：{issue.snippet} — {issue.suggestion}
            </li>
          ))}
        </ul>
      )}
      <textarea
        className="h-40 w-full resize-y rounded border border-border bg-bg p-2 font-mono text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
        placeholder="生成或手动撰写本节正文（引用格式 [cite:paper_key]）…"
        value={draft}
        onChange={(e) => onDraftChange(e.target.value)}
        disabled={busy || confirmed}
      />
      <div className="mt-2 flex items-center gap-2">
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={onGenerate}
          disabled={busy}
        >
          {section.content ? '重新生成' : 'AI 生成'}
        </button>
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={onSave}
          disabled={busy || confirmed}
        >
          保存
        </button>
        <button
          className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
          onClick={onConfirm}
          disabled={busy || confirmed || !citationOk}
          title={citationOk ? '' : '引用核验通过后才能确认'}
        >
          {confirmed ? '已确认' : '确认本节'}
        </button>
      </div>
    </div>
  );
}
