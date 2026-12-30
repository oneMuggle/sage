import { X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';

import type { UpdateState } from '../../electron/updateState';
import { useI18n } from '../shared/lib/i18n';
import { confirmDialog } from '../shared/ui/ConfirmDialog/confirmService';

function getErrorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === 'string') return error;
  return String(error);
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatUpdateDialogMarkdown(
  state: UpdateState | null,
  progress: number | null = null,
): string {
  const lines = [
    '# 应用更新状态摘要 (Update Dialog Summary)',
    '',
    `- **当前版本**: ${state?.currentVersion || '-'}`,
    `- **可用更新版本**: ${state?.availableUpdate?.version || '-'}`,
    `- **待安装版本**: ${state?.pendingUpdate?.version || '-'}`,
    `- **下载进度**: ${progress !== null ? `${Math.round(progress)}%` : '-'}`,
  ];
  const notes = state?.pendingUpdate?.releaseNotes ?? state?.availableUpdate?.releaseNotes;
  if (notes) {
    lines.push('', '## 更新说明', '', notes);
  }
  return lines.join('\n');
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatUpdateDialogJson(
  state: UpdateState | null,
  progress: number | null = null,
): string {
  return JSON.stringify(
    {
      exportedAt: new Date().toISOString(),
      state,
      progress,
    },
    null,
    2,
  );
}

/**
 * UpdateDialog — global modal that notifies the user about available updates.
 *
 * Lifecycle phases:
 *   1. "update available" — state.updateAvailable === true, no pendingUpdate
 *   2. "downloading"      — download progress events are flowing (0–100 %)
 *   3. "ready to install" — state.pendingUpdate is set
 *
 * P0-3 (2026-12-30): rendered as a non-blocking notice anchored to the
 * bottom-right corner (no backdrop, no aria-modal, no focus trap) so users
 * can keep working while an update is pending. The close button or ESC
 * defers the current version, same as the "Later" button.
 *
 * "Defer" records the current version; the dialog only reappears when a
 * different (newer) version is discovered.
 */
export function UpdateDialog() {
  const { t } = useI18n();
  const [state, setState] = useState<UpdateState | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [canRollback, setCanRollback] = useState<{ allowed: boolean; reason?: string }>({
    allowed: false,
  });
  const [dismissedVersion, setDismissedVersion] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isInFlight, setIsInFlight] = useState(false);
  const [localReleaseNotes, setLocalReleaseNotes] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDivElement>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const safeSetError = useCallback((message: string) => {
    if (!mountedRef.current) return;
    setError(message);
  }, []);

  const safeSetInFlight = useCallback((value: boolean) => {
    if (!mountedRef.current) return;
    setIsInFlight(value);
  }, []);

  useEffect(() => {
    const unlisten =
      window.electronAPI?.updates.onStateChanged((event) => {
        if (event.type === 'state') {
          setState(event.state);
          // Download complete → clear progress bar and in-flight flag
          if (event.state.pendingUpdate) {
            setProgress(null);
            setIsInFlight(false);
          }
        } else if (event.type === 'progress') {
          setProgress(event.percent);
        }
      }) ?? (() => undefined);

    void window.electronAPI?.updates
      .canRollback()
      .then((result) => {
        if (mountedRef.current) setCanRollback(result);
      })
      .catch(() => {
        /* ignore — rollback button stays disabled */
      });

    // 2026-12-22: 初始状态 hydration —— 弹窗只订阅增量事件，后台调度器或
    // 上次会话产生的可用更新需要主动拉一次快照才会显示。
    const initialPromise = window.electronAPI?.updates?.getState?.();
    if (initialPromise) {
      void initialPromise
        .then((initial) => {
          if (!mountedRef.current || !initial) return;
          // 事件可能先到：已有更实时的 state 时不覆盖。
          setState((current) => current ?? initial);
        })
        .catch(() => {
          /* ignore — 保持仅事件驱动 */
        });
    }

    return unlisten;
  }, []);

  useEffect(() => {
    const version = state?.availableUpdate?.version ?? state?.pendingUpdate?.version;
    if (!version) return;
    // 版本切换先清空旧说明（防旧版本残留）；远端 releaseNotes 仍作加载期 fallback。
    let cancelled = false;
    setLocalReleaseNotes(null);
    window.electronAPI?.changelogAPI
      ?.readReleaseNotes(version)
      .then((content) => {
        if (mountedRef.current && !cancelled) setLocalReleaseNotes(content);
      })
      .catch(() => {
        /* ignore */
      });
    return () => {
      cancelled = true;
    };
  }, [state?.availableUpdate?.version, state?.pendingUpdate?.version]);

  // ── Helpers ────────────────────────────────────────────────────────────
  const runWithGuard = useCallback(
    async (operation: () => Promise<unknown>) => {
      if (isInFlight) return;
      setError(null);
      safeSetInFlight(true);
      try {
        await operation();
      } catch (err: unknown) {
        safeSetError(t('updateDialog.operationFailed').replace('{message}', getErrorMessage(err)));
      } finally {
        safeSetInFlight(false);
      }
    },
    [isInFlight, safeSetError, safeSetInFlight, t],
  );

  const handleDownload = useCallback(() => {
    void runWithGuard(() => window.electronAPI!.updates.download());
  }, [runWithGuard]);

  const handleInstall = useCallback(() => {
    void runWithGuard(() => window.electronAPI!.updates.install());
  }, [runWithGuard]);

  const handleDefer = useCallback(() => {
    // Record the version being dismissed so we only reappear for a NEW version.
    const version = state?.pendingUpdate?.version ?? state?.availableUpdate?.version ?? null;
    if (version) setDismissedVersion(version);
  }, [state]);

  const handleRollback = useCallback(async () => {
    if (!(await confirmDialog({ title: t('updateDialog.rollbackConfirm'), danger: true }))) return;
    void runWithGuard(() => window.electronAPI!.updates.rollback('manual'));
  }, [runWithGuard, t]);

  // ── Determine visibility ────────────────────────────────────────────────
  const currentDisplayVersion =
    state?.pendingUpdate?.version ?? state?.availableUpdate?.version ?? null;
  const hasPendingUpdate = state?.pendingUpdate != null;
  const isUpdateAvailable = state?.updateAvailable === true;
  const isDownloading = progress !== null && !hasPendingUpdate;
  const isDismissed =
    dismissedVersion != null &&
    currentDisplayVersion != null &&
    dismissedVersion === currentDisplayVersion;
  const isVisible = !isDismissed && (hasPendingUpdate || isUpdateAvailable || isDownloading);

  // ESC 关闭通知（等同「稍后」——记下当前版本）；hooks 须在早退之前注册。
  useEffect(() => {
    if (!isVisible) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        handleDefer();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isVisible, handleDefer]);

  if (!isVisible) return null;

  // ── Phase 3: Download complete — ready to install ───────────────────────
  if (hasPendingUpdate) {
    const version = state!.pendingUpdate!.version;
    return (
      <DialogShell
        ariaLabel={t('updateDialog.readyToInstall')}
        dialogRef={dialogRef}
        error={error}
        onClose={handleDefer}
      >
        <h3 className="text-sm font-semibold text-text mb-2">{t('updateDialog.readyToInstall')}</h3>
        <p className="text-xs text-text-secondary mb-4">
          {t('updateDialog.readyMessage').replace('{version}', version)}
        </p>
        <DialogFooter
          primaryLabel={t('updateDialog.installNow')}
          onPrimary={handleInstall}
          secondaryLabel={t('updateDialog.restartLater')}
          onSecondary={handleDefer}
          canRollback={canRollback.allowed}
          rollbackLabel={t('updateDialog.rollback')}
          onRollback={handleRollback}
          rollbackDisabled={!canRollback.allowed || isInFlight}
          primaryDisabled={isInFlight}
        />
      </DialogShell>
    );
  }

  // ── Phase 2: Downloading ────────────────────────────────────────────────
  if (isDownloading) {
    const version = state?.availableUpdate?.version ?? state?.currentVersion ?? '';
    const percent = Math.round(progress!);
    return (
      <DialogShell
        ariaLabel={t('updateDialog.downloading').replace('{version}', version)}
        dialogRef={dialogRef}
        error={error}
        onClose={handleDefer}
      >
        <h3 className="text-sm font-semibold text-text mb-2">
          {t('updateDialog.downloading').replace('{version}', version)}
        </h3>
        <div className="mb-4">
          <div className="w-full h-2 bg-border rounded overflow-hidden">
            <div
              className="h-full bg-primary transition-all duration-200"
              style={{ width: `${percent}%` }}
              role="progressbar"
              aria-valuenow={percent}
              aria-valuemin={0}
              aria-valuemax={100}
              data-testid="update-dialog-progress"
            />
          </div>
          <p className="text-xs text-muted mt-1 text-right" data-testid="update-dialog-percent">
            {percent}%
          </p>
        </div>
        <DialogFooter
          secondaryLabel={t('updateDialog.later')}
          onSecondary={handleDefer}
          canRollback={canRollback.allowed}
          rollbackLabel={t('updateDialog.rollback')}
          onRollback={handleRollback}
          rollbackDisabled={!canRollback.allowed || isInFlight}
          primaryDisabled={isInFlight}
        />
      </DialogShell>
    );
  }

  // ── Phase 1: Update available (not yet downloaded) ──────────────────────
  const version = state?.availableUpdate?.version ?? '';
  const releaseNotes = state?.availableUpdate?.releaseNotes;
  // 本地 release-notes 是用户友好说明（Markdown），优先于远端 releaseNotes
  //（GitHub release body，历史版本是通用模板 + PR 列表），缺失时才回退。
  const effectiveReleaseNotes = localReleaseNotes || releaseNotes || null;
  const isLocalNotes = !!localReleaseNotes;
  return (
    <DialogShell
      ariaLabel={t('updateDialog.newVersion').replace('{version}', version)}
      dialogRef={dialogRef}
      error={error}
      onClose={handleDefer}
    >
      <h3 className="text-sm font-semibold text-text mb-2">
        {t('updateDialog.newVersion').replace('{version}', version)}
      </h3>
      <div className="mb-4 max-h-[300px] overflow-y-auto">
        <p className="text-xs text-text-secondary font-medium mb-1">
          {t('updateDialog.releaseNotes')}
        </p>
        {effectiveReleaseNotes ? (
          isLocalNotes ? (
            <div className="prose prose-xs dark:prose-invert max-w-none text-xs text-text-secondary leading-relaxed">
              <ReactMarkdown
                components={{
                  h1: ({ children }) => (
                    <h1 className="text-sm font-semibold text-text mb-1">{children}</h1>
                  ),
                  h2: ({ children }) => (
                    <h2 className="text-xs font-semibold text-text mt-2 mb-1">{children}</h2>
                  ),
                  h3: ({ children }) => (
                    <h3 className="text-xs font-medium text-text mt-1 mb-0.5">{children}</h3>
                  ),
                  p: ({ children }) => <p className="mb-1">{children}</p>,
                  ul: ({ children }) => <ul className="list-disc list-inside mb-1">{children}</ul>,
                  li: ({ children }) => <li className="mb-0.5">{children}</li>,
                  table: ({ children }) => (
                    <div className="overflow-x-auto mb-1">
                      <table className="min-w-full text-xs border border-border rounded">
                        {children}
                      </table>
                    </div>
                  ),
                  th: ({ children }) => (
                    <th className="px-2 py-1 text-left font-medium text-text border-b border-border">
                      {children}
                    </th>
                  ),
                  td: ({ children }) => (
                    <td className="px-2 py-1 text-text-secondary border-b border-border">
                      {children}
                    </td>
                  ),
                  hr: () => <hr className="my-2 border-border" />,
                  blockquote: ({ children }) => (
                    <blockquote className="border-l-2 border-primary/30 pl-2 italic my-1">
                      {children}
                    </blockquote>
                  ),
                  a: ({ href, children }) => (
                    <a
                      href={href}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-primary hover:underline"
                    >
                      {children}
                    </a>
                  ),
                }}
              >
                {localReleaseNotes}
              </ReactMarkdown>
            </div>
          ) : (
            <pre className="text-xs text-text-secondary whitespace-pre-wrap break-words font-sans leading-relaxed">
              {effectiveReleaseNotes}
            </pre>
          )
        ) : (
          <p className="text-xs text-muted italic" data-testid="update-dialog-no-notes">
            {t('updateDialog.noReleaseNotes')}
          </p>
        )}
      </div>
      <DialogFooter
        primaryLabel={t('updateDialog.downloadNow')}
        onPrimary={handleDownload}
        secondaryLabel={t('updateDialog.later')}
        onSecondary={handleDefer}
        canRollback={canRollback.allowed}
        rollbackLabel={t('updateDialog.rollback')}
        onRollback={handleRollback}
        rollbackDisabled={!canRollback.allowed || isInFlight}
        primaryDisabled={isInFlight}
      />
    </DialogShell>
  );
}

// ── Private sub-components ──────────────────────────────────────────────────

interface DialogShellProps {
  ariaLabel: string;
  children: React.ReactNode;
  dialogRef: React.RefObject<HTMLDivElement>;
  error: string | null;
  onClose: () => void;
}

function DialogShell({ ariaLabel, children, dialogRef, error, onClose }: DialogShellProps) {
  const { t } = useI18n();
  return (
    <div
      className="fixed bottom-4 right-4 z-50"
      role="presentation"
      data-testid="update-dialog-overlay"
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-label={ariaLabel}
        data-testid="update-dialog"
        className="bg-surface border border-border rounded-lg w-[420px] max-w-[calc(100vw-2rem)] p-5 shadow-xl outline-none"
      >
        <div className="mb-2 flex items-center justify-end gap-1.5 text-ui-2xs">
          <button
            type="button"
            data-testid="update-dialog-close"
            aria-label={t('updateDialog.close')}
            onClick={onClose}
            className="rounded p-1 text-muted hover:bg-bg-hover"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
        {error && (
          <div
            role="alert"
            data-testid="update-dialog-error"
            className="mb-3 px-3 py-2 text-xs rounded bg-danger/10 text-danger border border-danger/30"
          >
            {error}
          </div>
        )}
        {children}
      </div>
    </div>
  );
}

interface DialogFooterProps {
  primaryLabel?: string;
  onPrimary?: () => void;
  secondaryLabel: string;
  onSecondary: () => void;
  canRollback: boolean;
  rollbackLabel: string;
  onRollback: () => void;
  rollbackDisabled: boolean;
  primaryDisabled?: boolean;
}

function DialogFooter({
  primaryLabel,
  onPrimary,
  secondaryLabel,
  onSecondary,
  canRollback,
  rollbackLabel,
  onRollback,
  rollbackDisabled,
  primaryDisabled,
}: DialogFooterProps) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
      {canRollback ? (
        <button
          type="button"
          data-testid="update-dialog-rollback"
          onClick={onRollback}
          disabled={rollbackDisabled}
          className="text-xs text-primary underline-offset-2 hover:underline disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {rollbackLabel}
        </button>
      ) : (
        <span />
      )}
      <div className="flex gap-2">
        {secondaryLabel && (
          <button
            type="button"
            data-testid="update-dialog-secondary"
            onClick={onSecondary}
            className="px-3 py-1.5 text-xs border border-border rounded text-text-secondary hover:text-text hover:bg-bg-hover transition-colors"
          >
            {secondaryLabel}
          </button>
        )}
        {primaryLabel && onPrimary && (
          <button
            type="button"
            data-testid="update-dialog-primary"
            onClick={onPrimary}
            disabled={primaryDisabled}
            className="px-3 py-1.5 text-xs bg-primary text-text-inverse rounded hover:bg-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {primaryLabel}
          </button>
        )}
      </div>
    </div>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditUpdateDialogGovernance(
  state: {
    progressPercent?: number;
    hasValidVersion?: boolean;
  } = {},
): {
  module: 'src/components/UpdateDialog.tsx';
  phase: 'P152';
  progressPercent: number;
  hasValidVersion: boolean;
  healthy: boolean;
} {
  const progressPercent =
    typeof state.progressPercent === 'number' && Number.isFinite(state.progressPercent)
      ? Math.max(0, Math.min(100, Math.round(state.progressPercent)))
      : 0;
  const hasValidVersion = state.hasValidVersion !== false;
  return {
    module: 'src/components/UpdateDialog.tsx',
    phase: 'P152',
    progressPercent,
    hasValidVersion,
    healthy: hasValidVersion && progressPercent >= 0 && progressPercent <= 100,
  };
}
