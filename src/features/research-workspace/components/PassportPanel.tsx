/**
 * 流水线护照面板：导出快照 / 账本审计轨迹 / 从快照续接。
 *
 * 对应后端 /passport/export | /passport/boundaries | /passport/resume。
 * 折叠时不发起任何请求；展开后懒加载账本（refreshBoundaries）。
 * 续接支持两种定位：点待续接条目的「续接」（本地 hash 定位），
 * 或输入护照文件绝对路径（跨会话/跨机场景）。
 */

import { ChevronDown, ChevronRight, FileDown } from 'lucide-react';
import { useEffect, useState } from 'react';

import { useResearchWorkspaceStore } from '../researchWorkspaceStore';
import type { ArtifactVerificationStatus } from '../types';

function formatTime(iso: string | null): string {
  if (!iso) return '';
  return iso.slice(0, 19).replace('T', ' ');
}

const VERIFICATION_LABELS: Record<ArtifactVerificationStatus, string> = {
  verified: '产物已核验',
  stale: '存在失效产物（仅提示，不阻塞）',
  unverified: '部分产物未核验',
};

export function PassportPanel() {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const boundaries = useResearchWorkspaceStore((s) => s.passportBoundaries);
  const boundariesLoading = useResearchWorkspaceStore((s) => s.passportBoundariesLoading);
  const exporting = useResearchWorkspaceStore((s) => s.passportExporting);
  const resuming = useResearchWorkspaceStore((s) => s.passportResuming);
  const passportError = useResearchWorkspaceStore((s) => s.passportError);
  const lastExport = useResearchWorkspaceStore((s) => s.lastPassportExport);
  const lastResume = useResearchWorkspaceStore((s) => s.lastPassportResume);
  const exportPassport = useResearchWorkspaceStore((s) => s.exportPassport);
  const refreshBoundaries = useResearchWorkspaceStore((s) => s.refreshBoundaries);
  const resumeFromPassport = useResearchWorkspaceStore((s) => s.resumeFromPassport);

  const [open, setOpen] = useState(false);
  const [passportPath, setPassportPath] = useState('');
  const [force, setForce] = useState(false);
  const [note, setNote] = useState('');

  useEffect(() => {
    if (open && activeProjectId) void refreshBoundaries();
  }, [open, activeProjectId, refreshBoundaries]);

  if (!activeProjectId) return null;

  const pendingCount = boundaries.filter((entry) => entry.awaiting_resume).length;
  const busy = exporting || resuming;

  const handleResumeByPath = () => {
    const path = passportPath.trim();
    if (!path || busy) return;
    void resumeFromPassport({
      passportPath: path,
      force,
      note: note.trim() || undefined,
    });
  };

  return (
    <div className="shrink-0 border-b border-border bg-surface">
      <button
        className="flex w-full items-center gap-2 px-4 py-1.5 text-xs text-text-muted hover:bg-bg-hover"
        onClick={() => setOpen((prev) => !prev)}
      >
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className="font-medium text-text">流水线护照</span>
        {pendingCount > 0 ? (
          <span className="rounded bg-warning/10 px-1.5 py-0.5 text-warning">
            {pendingCount} 条待续接
          </span>
        ) : null}
      </button>

      {open ? (
        <div className="space-y-3 px-4 pb-3">
          {passportError ? <p className="text-xs text-error">{passportError}</p> : null}

          {/* 导出快照 */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              className="flex items-center gap-1 rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
              onClick={() => void exportPassport()}
              disabled={busy}
            >
              <FileDown size={12} />
              {exporting ? '导出中...' : '导出快照'}
            </button>
            {lastExport ? (
              <span className="break-all text-xs text-text-muted">
                已导出 <code className="font-mono text-text">{lastExport.hash}</code>
                {' → '}
                {lastExport.path}
                <span className="ml-2 text-text-muted">
                  （{lastExport.stage} → {lastExport.next_stage ?? '终态'}，产物{' '}
                  {lastExport.artifact_count} 项）
                </span>
              </span>
            ) : null}
          </div>

          {/* 账本列表 */}
          <div>
            <h4 className="mb-1 text-xs font-medium uppercase tracking-wide text-text-muted">
              边界账本（追加式审计轨迹）
            </h4>
            {boundariesLoading && boundaries.length === 0 ? (
              <p className="text-xs text-text-muted">加载中...</p>
            ) : boundaries.length === 0 ? (
              <p className="text-xs text-text-muted">尚无边界条目（导出快照后生成）</p>
            ) : (
              <ul className="max-h-40 space-y-1 overflow-y-auto">
                {boundaries.map((entry) => (
                  <li
                    key={`${entry.seq}-${entry.kind}`}
                    className="flex flex-wrap items-center gap-2 rounded border border-border bg-bg px-2 py-1 text-xs"
                  >
                    <span className="w-5 text-text-muted">{entry.seq}</span>
                    {entry.kind === 'boundary' ? (
                      <>
                        <code className="font-mono text-text">{entry.hash}</code>
                        <span className="text-text-muted">
                          {entry.stage} → {entry.next ?? '终态'}
                        </span>
                        {entry.awaiting_resume ? (
                          <>
                            <span className="rounded bg-warning/10 px-1.5 py-0.5 text-warning">
                              待续接
                            </span>
                            <button
                              className="rounded border border-border px-2 py-0.5 text-text-muted hover:bg-bg-hover disabled:opacity-50"
                              onClick={() =>
                                void resumeFromPassport({ hash: entry.hash ?? undefined })
                              }
                              disabled={busy}
                              title="用本地导出的护照文件续接"
                            >
                              续接
                            </button>
                          </>
                        ) : (
                          <span className="rounded bg-success/10 px-1.5 py-0.5 text-success">
                            已续接
                          </span>
                        )}
                      </>
                    ) : (
                      <>
                        <span className="rounded bg-primary/10 px-1.5 py-0.5 text-primary">
                          续接
                        </span>
                        <code className="font-mono text-text-muted">{entry.consumes_hash}</code>
                        <span className="text-text-muted">→ {entry.stage}</span>
                      </>
                    )}
                    <span className="ml-auto text-text-muted">
                      {formatTime(entry.generated_at)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* 从快照续接 */}
          <div className="space-y-1">
            <h4 className="text-xs font-medium uppercase tracking-wide text-text-muted">
              从快照续接（外部护照文件）
            </h4>
            <div className="flex flex-wrap items-center gap-2">
              <input
                className="min-w-0 flex-1 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
                placeholder="护照文件绝对路径（如 /path/to/passport-xxxxxxxxxxxx.json）"
                value={passportPath}
                onChange={(e) => setPassportPath(e.target.value)}
                disabled={busy}
              />
              <input
                className="w-40 rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
                placeholder="续接备注（可选）"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                disabled={busy}
              />
              <label className="flex items-center gap-1 text-xs text-text-muted">
                <input
                  type="checkbox"
                  checked={force}
                  onChange={(e) => setForce(e.target.checked)}
                  disabled={busy}
                />
                覆盖本地状态
              </label>
              <button
                className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
                onClick={handleResumeByPath}
                disabled={!passportPath.trim() || busy}
              >
                {resuming ? '续接中...' : '续接'}
              </button>
            </div>
          </div>

          {/* 续接结果 + 产物核验（advisory） */}
          {lastResume ? (
            <div className="rounded border border-border bg-bg px-2 py-1.5 text-xs">
              <p className="text-text">
                已从 <code className="font-mono">{lastResume.hash}</code> 续接到阶段{' '}
                <span className="font-medium">{lastResume.restored_stage}</span>
                {lastResume.previous_stage ? `（覆盖原阶段 ${lastResume.previous_stage}）` : ''}
                ，产物核验：{VERIFICATION_LABELS[lastResume.verification.status]}
              </p>
              {lastResume.verification.missing.length > 0 ? (
                <p className="mt-0.5 break-all text-error">
                  缺失：{lastResume.verification.missing.join('、')}
                </p>
              ) : null}
              {lastResume.verification.mismatched.length > 0 ? (
                <p className="mt-0.5 break-all text-error">
                  摘要不符：{lastResume.verification.mismatched.join('、')}
                </p>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
