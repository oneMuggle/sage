import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import ReactMarkdown from 'react-markdown';

import type { RemoteChangelogResult } from '../../../electron/remoteChangelog';
import { parseChangelog, generateSummary } from '../../lib/changelogParser';

export function ChangelogTab() {
  const [expandedVersions, setExpandedVersions] = useState<Set<string>>(new Set(['current']));
  const [refreshing, setRefreshing] = useState(false);
  const queryClient = useQueryClient();

  const {
    data: changelogResult,
    isLoading,
    error,
    refetch,
    isFetching,
  } = useQuery({
    queryKey: ['changelog-remote'],
    queryFn: async (): Promise<RemoteChangelogResult> => {
      // 2026-12-22: 优先从公开仓库拉取最新 CHANGELOG（主进程带 6h 缓存 +
      // 过期缓存/本地兜底）；桥接缺失（旧 mock / Web）时回退到本地打包文件。
      const remote = await window.electronAPI?.changelogAPI?.readRemote?.();
      if (remote?.content) return remote;
      const content = await window.electronAPI?.changelogAPI?.read();
      if (!content) throw new Error('无法读取更新日志');
      return { source: 'local', content };
    },
    staleTime: 5 * 60 * 1000,
  });
  const changelog = changelogResult?.content;

  // 手动刷新：force=true 跳过主进程 6h TTL 缓存（否则按钮在 TTL 内是 no-op）。
  const handleRefresh = async (): Promise<void> => {
    setRefreshing(true);
    try {
      const forced = await window.electronAPI?.changelogAPI?.readRemote?.(true);
      if (forced?.content) {
        queryClient.setQueryData(['changelog-remote'], forced);
        return;
      }
      await refetch();
    } catch {
      await refetch();
    } finally {
      setRefreshing(false);
    }
  };

  const { data: availableReleaseNotes = [] } = useQuery({
    queryKey: ['release-notes-list'],
    queryFn: () => window.electronAPI?.changelogAPI?.listReleaseNotes() ?? Promise.resolve([]),
    staleTime: 5 * 60 * 1000,
  });

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="animate-pulse text-text-secondary">加载更新日志...</div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="text-error">
          加载失败: {error instanceof Error ? error.message : String(error)}
        </div>
      </div>
    );
  }

  if (!changelog) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="text-text-secondary">暂无更新日志</div>
      </div>
    );
  }

  const entries = parseChangelog(changelog);
  const summary = generateSummary(entries);

  const toggleVersion = (version: string) => {
    setExpandedVersions((prev) => {
      const next = new Set(prev);
      if (next.has(version)) {
        next.delete(version);
      } else {
        next.add(version);
      }
      return next;
    });
  };

  const hasReleaseNotes = (version: string) => availableReleaseNotes.includes(version);

  return (
    <div className="max-w-4xl mx-auto px-8 py-8">
      {/* 2026-12-22: 数据来源 + 手动刷新（远端仓库 / 本地缓存 / 应用内置） */}
      {changelogResult && (
        <div
          className="mb-3 flex items-center justify-end gap-2 text-xs text-text-secondary"
          data-testid="changelog-source-bar"
        >
          <span data-testid="changelog-source">
            {changelogResult.source === 'remote'
              ? '来自公开仓库'
              : changelogResult.source === 'cache'
                ? changelogResult.stale
                  ? '离线缓存（已过期）'
                  : '本地缓存'
                : '应用内置'}
          </span>
          {changelogResult.fetchedAt && (
            <span>· 更新于 {new Date(changelogResult.fetchedAt).toLocaleString()}</span>
          )}
          <button
            type="button"
            data-testid="changelog-refresh"
            onClick={() => void handleRefresh()}
            disabled={refreshing || isFetching}
            className="px-2 py-0.5 rounded border border-border text-text-secondary hover:bg-bg-hover disabled:opacity-50"
          >
            {refreshing || isFetching ? '刷新中...' : '刷新'}
          </button>
        </div>
      )}
      {/* Current Version Summary */}
      {summary.currentVersion && (
        <section className="mb-8">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-2xl font-semibold text-text">
              当前版本: {summary.currentVersion.version}
            </h2>
            <span className="text-sm text-text-secondary">📅 {summary.currentVersion.date}</span>
          </div>

          {hasReleaseNotes(summary.currentVersion.version) ? (
            <ReleaseNotesContent version={summary.currentVersion.version} />
          ) : (
            <>
              {summary.highlightsByCategory.major.length > 0 && (
                <div className="mb-6">
                  <h3 className="text-lg font-semibold mb-3 text-text flex items-center gap-2">
                    <span>🚀</span>
                    <span>重大功能 ({summary.highlightsByCategory.major.length})</span>
                  </h3>
                  <ul className="space-y-2">
                    {summary.highlightsByCategory.major.map((item, idx) => (
                      <li key={idx} className="flex items-start gap-2 text-text">
                        <span className="text-primary mt-1">•</span>
                        <span className="flex-1">{item}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {summary.highlightsByCategory.improvements.length > 0 && (
                <div className="mb-6">
                  <h3 className="text-lg font-semibold mb-3 text-text flex items-center gap-2">
                    <span>✨</span>
                    <span>改进 ({summary.highlightsByCategory.improvements.length})</span>
                  </h3>
                  <ul className="space-y-2">
                    {summary.highlightsByCategory.improvements.map((item, idx) => (
                      <li key={idx} className="flex items-start gap-2 text-text">
                        <span className="text-primary mt-1">•</span>
                        <span className="flex-1">{item}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {summary.highlightsByCategory.fixes.length > 0 && (
                <div className="mb-6">
                  <h3 className="text-lg font-semibold mb-3 text-text flex items-center gap-2">
                    <span>🐛</span>
                    <span>修复 ({summary.highlightsByCategory.fixes.length})</span>
                  </h3>
                  <ul className="space-y-2">
                    {summary.highlightsByCategory.fixes.map((item, idx) => (
                      <li key={idx} className="flex items-start gap-2 text-text">
                        <span className="text-primary mt-1">•</span>
                        <span className="flex-1">{item}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </section>
      )}

      {/* Recent Versions */}
      {summary.recentVersions.length > 0 && (
        <section>
          <h2 className="text-2xl font-semibold mb-4 text-text flex items-center gap-2">
            <span>📜</span>
            <span>历史版本</span>
          </h2>
          <div className="space-y-4">
            {summary.recentVersions.map((entry) => (
              <div
                key={entry.version}
                className="border border-border rounded-radius-sm overflow-hidden"
              >
                <button
                  onClick={() => toggleVersion(entry.version)}
                  className="w-full px-4 py-3 flex items-center justify-between bg-surface hover:bg-bg-hover transition-colors text-left"
                >
                  <div className="flex items-center gap-3">
                    <span className="text-text-secondary">
                      {expandedVersions.has(entry.version) ? '▼' : '▶'}
                    </span>
                    <span className="font-semibold text-text">{entry.version}</span>
                    <span className="text-sm text-text-secondary">{entry.date}</span>
                    {hasReleaseNotes(entry.version) && (
                      <span className="px-2 py-0.5 rounded bg-primary/10 text-primary text-xs">
                        用户说明
                      </span>
                    )}
                  </div>
                  <div className="flex gap-2 text-xs">
                    {!hasReleaseNotes(entry.version) && entry.highlights.major.length > 0 && (
                      <span className="px-2 py-1 rounded bg-primary/10 text-primary">
                        {entry.highlights.major.length} 功能
                      </span>
                    )}
                    {!hasReleaseNotes(entry.version) && entry.highlights.fixes.length > 0 && (
                      <span className="px-2 py-1 rounded bg-success/10 text-success">
                        {entry.highlights.fixes.length} 修复
                      </span>
                    )}
                  </div>
                </button>
                {expandedVersions.has(entry.version) && (
                  <div className="px-4 py-3 bg-bg border-t border-border">
                    {hasReleaseNotes(entry.version) ? (
                      <ReleaseNotesContent version={entry.version} />
                    ) : (
                      entry.raw && (
                        <pre className="text-xs text-text-secondary whitespace-pre-wrap font-sans">
                          {entry.raw}
                        </pre>
                      )
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {/* View Full Changelog Link */}
      <div className="mt-8 text-center">
        <a
          href="https://github.com/oneMuggle/sage/blob/release/win7/CHANGELOG.md"
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary hover:underline text-sm"
        >
          查看完整技术变更日志 →
        </a>
      </div>
    </div>
  );
}

function ReleaseNotesContent({ version }: { version: string }) {
  const { data: content, isLoading } = useQuery({
    queryKey: ['release-notes', version],
    queryFn: () =>
      window.electronAPI?.changelogAPI?.readReleaseNotes(version) ?? Promise.resolve(null),
    staleTime: 5 * 60 * 1000,
  });

  if (isLoading) {
    return <div className="animate-pulse text-text-secondary text-sm">加载中...</div>;
  }

  if (!content) {
    return null;
  }

  return (
    <div className="prose prose-sm dark:prose-invert max-w-none">
      <ReactMarkdown
        components={{
          h1: ({ children }) => (
            <h1 className="text-xl font-semibold text-text mb-2">{children}</h1>
          ),
          h2: ({ children }) => (
            <h2 className="text-lg font-semibold text-text mt-4 mb-2 flex items-center gap-2">
              {children}
            </h2>
          ),
          h3: ({ children }) => (
            <h3 className="text-base font-medium text-text mt-3 mb-1">{children}</h3>
          ),
          p: ({ children }) => <p className="text-text-secondary mb-2">{children}</p>,
          ul: ({ children }) => (
            <ul className="list-disc list-inside text-text-secondary mb-2">{children}</ul>
          ),
          li: ({ children }) => <li className="mb-1">{children}</li>,
          table: ({ children }) => (
            <div className="overflow-x-auto mb-3">
              <table className="min-w-full text-sm border border-border rounded">{children}</table>
            </div>
          ),
          thead: ({ children }) => <thead className="bg-surface">{children}</thead>,
          th: ({ children }) => (
            <th className="px-3 py-2 text-left font-medium text-text border-b border-border">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="px-3 py-2 text-text-secondary border-b border-border">{children}</td>
          ),
          hr: () => <hr className="my-4 border-border" />,
          blockquote: ({ children }) => (
            <blockquote className="border-l-4 border-primary/30 pl-4 text-text-secondary italic my-2">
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
        {content}
      </ReactMarkdown>
    </div>
  );
}

export interface HelpChangelogTabAuditInput {
  releaseEntryVersions: string[];
  hasReleaseDates: boolean;
  latestEntryHighlighted: boolean;
}

export interface HelpChangelogTabAuditReport {
  uniqueReleaseCount: number;
  hasReleaseDates: boolean;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateHelpChangelogTabGovernanceAudit(
  input: HelpChangelogTabAuditInput,
): HelpChangelogTabAuditReport {
  const issueCodes: string[] = [];
  const normalized = input.releaseEntryVersions
    .map((ver) => ver.trim())
    .filter((ver) => ver.length > 0);
  const uniqueReleaseCount = new Set(normalized).size;
  if (uniqueReleaseCount === 0) {
    issueCodes.push('HELP_CHANGELOG_ENTRIES_EMPTY');
  }
  if (uniqueReleaseCount !== normalized.length) {
    issueCodes.push('HELP_CHANGELOG_DUPLICATE_VERSION');
  }
  if (!input.hasReleaseDates) {
    issueCodes.push('HELP_CHANGELOG_DATES_MISSING');
  }
  return {
    uniqueReleaseCount,
    hasReleaseDates: input.hasReleaseDates,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}
