/**
 * 修订教练阶段：苏格拉底式修订对话（轮次上限由后端 max_rounds 下发）。
 *
 * 数据来自 peerReviewApi 的改进路线图（store.peerReviewReport.roadmap），
 * 会话通过 revisionCoachApi 建立并保存在 store.revisionSession。
 */

import { memo, useMemo, useState } from 'react';

import { revisionCoachApi } from '../../../shared/api/revisionCoachApi';
import { RrMatrixPanel } from '../components/RrMatrixPanel';
import { StageGateBar } from '../components/StageGateBar';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

const STATUS_LABELS: Record<string, string> = {
  active: '本轮进行中',
  round_completed: '本轮已结束',
  closed: '会话已关闭',
};

const ROLE_LABELS: Record<string, string> = {
  coach: '教练',
  user: '作者',
};

/**
 * 修订前基线稿（按 session.id 暂存于模块级 Map）：切阶段卸载组件后仍保留，
 * 避免 R&R 矩阵的防漂移比对静默失效；会话 id 为 UUID，进程内无清理压力。
 */
const baselineDraftBySession = new Map<string, string>();

export const RevisionStage = memo(function RevisionStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const pipelineState = useResearchWorkspaceStore((s) => s.pipelineState);
  const report = useResearchWorkspaceStore((s) => s.peerReviewReport);
  const session = useResearchWorkspaceStore((s) => s.revisionSession);
  const setRevisionSession = useResearchWorkspaceStore((s) => s.setRevisionSession);
  const draft = useResearchWorkspaceStore((s) => s.draft);
  const setDraft = useResearchWorkspaceStore((s) => s.setDraft);

  const [busy, setBusy] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [patchItem, setPatchItem] = useState('');
  const [oldText, setOldText] = useState('');
  const [newText, setNewText] = useState('');
  const [patchRationale, setPatchRationale] = useState('');

  const roadmap = useMemo(() => report?.roadmap.map((item) => item.description) ?? [], [report]);

  const run = async (fn: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setRunError(null);
    try {
      await fn();
    } catch (err) {
      setRunError(err instanceof Error ? err.message : '修订操作失败');
    } finally {
      setBusy(false);
    }
  };

  const startSession = () =>
    run(async () => {
      if (!activeProjectId) return;
      const created = await revisionCoachApi.start(
        activeProjectId,
        '',
        roadmap,
        pipelineState?.max_revision_rounds,
      );
      // 快照修订前基线稿，供 R&R 矩阵的修订防漂移评估（drift）比对
      baselineDraftBySession.set(created.id, draft);
      setRevisionSession(created);
    });

  const sendTurn = () =>
    run(async () => {
      if (!session || !message.trim()) return;
      setRevisionSession(await revisionCoachApi.turn(session.id, message.trim()));
      setMessage('');
    });

  const finishRound = () =>
    run(async () => {
      if (!session) return;
      // addressed_titles 由后端根据已应用补丁确定性推导
      setRevisionSession(await revisionCoachApi.completeRound(session.id, []));
    });

  const propose = () =>
    run(async () => {
      if (!session || !oldText.trim() || !newText.trim()) return;
      setRevisionSession(
        await revisionCoachApi.proposePatch(
          session.id,
          oldText.trim(),
          newText.trim(),
          patchItem,
          patchRationale.trim(),
        ),
      );
      setOldText('');
      setNewText('');
      setPatchRationale('');
    });

  const apply = (patchId: string) =>
    run(async () => {
      if (!session) return;
      const result = await revisionCoachApi.applyPatch(session.id, patchId, draft);
      setRevisionSession(result.session);
      setDraft(result.draft);
    });

  const startNextRound = () =>
    run(async () => {
      if (!session) return;
      setRevisionSession(await revisionCoachApi.nextRound(session.id));
    });

  const canFinishPipeline =
    session?.status === 'round_completed' || session?.status === 'max_rounds_reached';

  const roundPatches = session
    ? (session.patches ?? []).filter((p) => p.round_number === session.current_round)
    : [];
  const appliedItems = Array.from(
    new Set(roundPatches.filter((p) => p.applied && p.roadmap_item).map((p) => p.roadmap_item)),
  );
  const truncate = (text: string, limit = 40) =>
    text.length <= limit ? text : `${text.slice(0, limit)}…`;

  const actions = (
    <>
      {session && session.status === 'active' && (
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void finishRound()}
          disabled={busy}
        >
          结束本轮
        </button>
      )}
      {session?.status === 'round_completed' && session.current_round < session.max_rounds && (
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void startNextRound()}
          disabled={busy}
        >
          开启第 {session.current_round + 1} 轮
        </button>
      )}
    </>
  );

  return (
    <StageShell
      title="修订教练"
      description={
        session
          ? `教练以苏格拉底式提问引导你逐条回应审稿意见，最多 ${session.max_rounds} 轮。`
          : '教练以苏格拉底式提问引导你逐条回应审稿意见。'
      }
      actions={actions}
    >
      <div className="flex min-h-0 flex-1 flex-col">
        {runError && (
          <p className="border-b border-error/30 bg-error/5 px-4 py-2 text-sm text-error">
            {runError}
          </p>
        )}

        {!session ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6">
            <p className="text-sm text-text-muted">
              {roadmap.length > 0
                ? `将围绕 ${roadmap.length} 条审稿改进项展开修订对话。`
                : '尚未运行模拟审稿，修订会话将不包含改进路线图。'}
            </p>
            <button
              className="rounded bg-primary px-3 py-1.5 text-sm text-white disabled:opacity-50"
              onClick={() => void startSession()}
              disabled={busy || !activeProjectId}
            >
              {busy ? '创建中...' : '开始修订会话'}
            </button>
            {roadmap.length > 0 && (
              <ul className="mt-2 max-w-md space-y-1 text-xs text-text-muted">
                {roadmap.map((item, idx) => (
                  <li key={idx}>· {item}</li>
                ))}
              </ul>
            )}
          </div>
        ) : (
          <>
            <div className="flex items-center gap-3 border-b border-border px-4 py-2 text-xs text-text-muted">
              <span>
                第 {session.current_round} / {session.max_rounds} 轮
              </span>
              <span>
                {session.status === 'max_rounds_reached'
                  ? `已达 ${session.max_rounds} 轮上限`
                  : (STATUS_LABELS[session.status] ?? session.status)}
              </span>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto p-4">
              {session.turns.length === 0 && (
                <p className="text-center text-sm text-text-muted">
                  会话已创建，发送第一条回应开始对话。
                </p>
              )}
              {session.turns.map((turn) => (
                <div
                  key={turn.turn_number}
                  className={`rounded p-3 text-sm ${
                    turn.role === 'coach'
                      ? 'border border-border bg-surface text-text'
                      : 'ml-8 bg-primary/10 text-text'
                  }`}
                >
                  <div className="mb-1 text-xs text-text-muted">
                    {ROLE_LABELS[turn.role] ?? turn.role}
                  </div>
                  <p className="whitespace-pre-wrap">{turn.content}</p>
                </div>
              ))}

              {session.rounds.some((r) => r.delta_summary) && (
                <div className="rounded border border-border bg-bg p-3 text-xs text-text-muted">
                  <div className="mb-1 font-medium text-text">已完成轮次摘要</div>
                  {session.rounds
                    .filter((r) => r.delta_summary)
                    .map((r) => (
                      <p key={r.round_number} className="mt-1 whitespace-pre-wrap">
                        第 {r.round_number} 轮：{r.delta_summary}
                      </p>
                    ))}
                </div>
              )}

              <RrMatrixPanel
                session={session}
                report={report}
                draft={draft}
                previousDraft={baselineDraftBySession.get(session.id)}
              />

              {session.status === 'active' && (
                <div className="rounded border border-border bg-surface p-3">
                  <div className="mb-2 text-xs text-text-muted">
                    修订补丁：由你提出改动，「应用」后确定性写入稿件；已应用补丁在结束本轮时计入
                    delta。
                  </div>
                  {appliedItems.length > 0 && (
                    <ul className="mb-2 space-y-1 text-xs text-text">
                      {appliedItems.map((item) => (
                        <li key={item}>✔ 已回应：{item}</li>
                      ))}
                    </ul>
                  )}
                  {roundPatches.length > 0 && (
                    <ul className="mb-3 space-y-2">
                      {roundPatches.map((patch) => (
                        <li key={patch.id} className="rounded bg-bg p-2 text-xs">
                          <div className="flex items-center gap-2">
                            <span
                              className={
                                patch.applied ? 'text-primary' : 'font-medium text-text-muted'
                              }
                            >
                              {patch.applied ? '已应用' : '未应用'}
                            </span>
                            <span className="text-text">
                              {patch.roadmap_item || '未关联路线图项'}
                            </span>
                            {!patch.applied && (
                              <button
                                className="ml-auto rounded border border-border px-2 py-0.5 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
                                onClick={() => void apply(patch.id)}
                                disabled={busy || !draft.trim()}
                              >
                                应用
                              </button>
                            )}
                          </div>
                          <p className="mt-1 text-text-muted">
                            「{truncate(patch.old_text)}」→「{truncate(patch.new_text)}」
                          </p>
                          {patch.rationale && (
                            <p className="mt-1 text-text-muted">理由：{patch.rationale}</p>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                  <div className="space-y-2 border-t border-border pt-3">
                    <select
                      className="w-full rounded border border-border bg-bg p-1.5 text-xs text-text"
                      value={patchItem}
                      onChange={(e) => setPatchItem(e.target.value)}
                    >
                      <option value="">不关联路线图项</option>
                      {roadmap.map((item) => (
                        <option key={item} value={item}>
                          {item}
                        </option>
                      ))}
                    </select>
                    <textarea
                      className="h-16 w-full resize-none rounded border border-border bg-bg p-2 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
                      placeholder="原文片段（须在当前稿件中唯一出现，支持忽略空白差异）"
                      value={oldText}
                      onChange={(e) => setOldText(e.target.value)}
                    />
                    <textarea
                      className="h-16 w-full resize-none rounded border border-border bg-bg p-2 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
                      placeholder="替换后的新文"
                      value={newText}
                      onChange={(e) => setNewText(e.target.value)}
                    />
                    <input
                      className="w-full rounded border border-border bg-bg p-1.5 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
                      placeholder="改动理由（可选）"
                      value={patchRationale}
                      onChange={(e) => setPatchRationale(e.target.value)}
                    />
                    <div className="flex justify-end">
                      <button
                        className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
                        onClick={() => void propose()}
                        disabled={!oldText.trim() || !newText.trim() || busy}
                      >
                        提议补丁
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>

            {session.status === 'active' && (
              <div className="border-t border-border bg-surface p-3">
                <textarea
                  className="h-24 w-full resize-none rounded border border-border bg-bg p-2 text-sm text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
                  placeholder="回应教练的提问，说明你的修改思路或遇到的困难..."
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                />
                <div className="mt-2 flex justify-end">
                  <button
                    className="rounded bg-primary px-3 py-1.5 text-sm text-white disabled:opacity-50"
                    onClick={() => void sendTurn()}
                    disabled={!message.trim() || busy}
                  >
                    {busy ? '发送中...' : '发送'}
                  </button>
                </div>
              </div>
            )}
            {session.status === 'max_rounds_reached' && (
              <p className="border-t border-border bg-surface p-3 text-center text-xs text-text-muted">
                已完成 {session.max_rounds} 轮修订，可进入终检。
              </p>
            )}
          </>
        )}
      </div>
      <StageGateBar
        confirmLabel="确认修订完成，进入终检"
        disabledReason={canFinishPipeline ? null : '当前轮次尚未结束'}
      />
    </StageShell>
  );
});
