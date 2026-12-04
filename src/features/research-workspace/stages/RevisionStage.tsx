/**
 * 修订教练阶段：苏格拉底式 2 轮修订对话。
 *
 * 数据来自 peerReviewApi 的改进路线图（store.peerReviewReport.roadmap），
 * 会话通过 revisionCoachApi 建立并保存在 store.revisionSession。
 */

import { memo, useMemo, useState } from 'react';

import { revisionCoachApi } from '../../../shared/api/revisionCoachApi';
import { StageShell } from '../components/StageShell';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

const STATUS_LABELS: Record<string, string> = {
  active: '本轮进行中',
  round_completed: '本轮已结束',
  max_rounds_reached: '已达 2 轮上限',
  closed: '会话已关闭',
};

const ROLE_LABELS: Record<string, string> = {
  coach: '教练',
  user: '作者',
};

const MAX_ROUNDS = 2;

export const RevisionStage = memo(function RevisionStage() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const report = useResearchWorkspaceStore((s) => s.peerReviewReport);
  const session = useResearchWorkspaceStore((s) => s.revisionSession);
  const setRevisionSession = useResearchWorkspaceStore((s) => s.setRevisionSession);
  const advanceStage = useResearchWorkspaceStore((s) => s.advanceStage);

  const [busy, setBusy] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [addressed, setAddressed] = useState<Set<string>>(new Set());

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
      setRevisionSession(await revisionCoachApi.start(activeProjectId, '', roadmap));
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
      setRevisionSession(await revisionCoachApi.completeRound(session.id, [...addressed]));
      setAddressed(new Set());
    });

  const startNextRound = () =>
    run(async () => {
      if (!session) return;
      setRevisionSession(await revisionCoachApi.nextRound(session.id));
    });

  const canFinishPipeline =
    session?.status === 'round_completed' || session?.status === 'max_rounds_reached';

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
      {session?.status === 'round_completed' && session.current_round < MAX_ROUNDS && (
        <button
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void startNextRound()}
          disabled={busy}
        >
          开启第 {session.current_round + 1} 轮
        </button>
      )}
      <button
        className="rounded bg-primary px-2 py-1 text-xs text-white disabled:opacity-50"
        onClick={() => void advanceStage()}
        disabled={!canFinishPipeline || busy}
      >
        进入终检
      </button>
    </>
  );

  return (
    <StageShell
      title="修订教练"
      description="教练以苏格拉底式提问引导你逐条回应审稿意见，最多 2 轮。"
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
                第 {session.current_round} / {MAX_ROUNDS} 轮
              </span>
              <span>{STATUS_LABELS[session.status] ?? session.status}</span>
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

              {session.status === 'active' && roadmap.length > 0 && (
                <div className="rounded border border-border bg-surface p-3">
                  <div className="mb-2 text-xs text-text-muted">
                    本轮已处理的改进项（结束本轮时记录）
                  </div>
                  <ul className="space-y-1">
                    {roadmap.map((item) => (
                      <li key={item}>
                        <label className="flex cursor-pointer items-start gap-2 text-xs text-text">
                          <input
                            type="checkbox"
                            className="mt-0.5"
                            checked={addressed.has(item)}
                            onChange={(e) =>
                              setAddressed((prev) => {
                                const next = new Set(prev);
                                if (e.target.checked) next.add(item);
                                else next.delete(item);
                                return next;
                              })
                            }
                          />
                          {item}
                        </label>
                      </li>
                    ))}
                  </ul>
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
                已完成 2 轮修订，可进入终检。
              </p>
            )}
          </>
        )}
      </div>
    </StageShell>
  );
});
