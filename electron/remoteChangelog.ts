// electron/remoteChangelog.ts
import { app } from 'electron';
import * as fs from 'fs/promises';
import * as path from 'path';
import { fetchCompat } from './fetchCompat';
import { logger } from './logger';

export type RemoteChangelogSource = 'remote' | 'cache' | 'local';

export interface RemoteChangelogResult {
  source: RemoteChangelogSource;
  content: string;
  /** ISO 8601 timestamp of the fetch that produced `content` (absent for local). */
  fetchedAt?: string;
  /** true when a stale cache / bundled local file is served after a failed refresh. */
  stale?: boolean;
}

export const CHANGELOG_CACHE_FILE = 'changelog-cache.json';
export const CHANGELOG_CACHE_TTL_MS = 6 * 60 * 60 * 1000;
export const CHANGELOG_MAX_BYTES = 2 * 1024 * 1024;
const FETCH_TIMEOUT_MS = 10_000;

interface ChangelogCacheEntry {
  etag?: string;
  fetchedAt: string;
  content: string;
}

export interface ChangelogServiceDeps {
  /** Resolve the GitHub repo backing the active update provider; null = local only. */
  repoResolver: () => Promise<{ owner: string; repo: string } | null>;
  /** Read the changelog bundled with the app (offline fallback). */
  localReader: () => Promise<string | null>;
  /** Override for tests; defaults to app.getPath('userData'). */
  userDataDir?: string;
  /** Override for tests; defaults to fetchCompat (global fetch when available). */
  fetchImpl?: typeof fetchCompat;
  /** Override for tests; defaults to Date.now. */
  now?: () => number;
}

/**
 * 2026-12-22: 更新日志拉取服务。
 *
 * 来源：https://raw.githubusercontent.com/{owner}/{repo}/main/CHANGELOG.md
 * （owner/repo 来自当前 active GitHub 更新源，内置默认 oneMuggle/sage）。
 *
 * 降级顺序：新鲜缓存(TTL 6h) → 远端(ETag 条件请求) → 过期缓存 → 打包内本地文件。
 * 响应校验：≤2MB、包含 `## [` 版本段。纯文本读取，无执行面。
 */
export class ChangelogService {
  private deps: ChangelogServiceDeps;
  private now: () => number;

  constructor(deps: ChangelogServiceDeps) {
    this.deps = deps;
    this.now = deps.now ?? Date.now;
  }

  async getChangelog(opts: { force?: boolean } = {}): Promise<RemoteChangelogResult> {
    const now = this.now();
    const cached = await this.readCache();
    // force=true（手动刷新）跳过 TTL 短路，仍带 ETag 条件请求。
    if (!opts.force && cached && now - Date.parse(cached.fetchedAt) < CHANGELOG_CACHE_TTL_MS) {
      return { source: 'cache', content: cached.content, fetchedAt: cached.fetchedAt };
    }
    let repo: { owner: string; repo: string } | null = null;
    try {
      repo = await this.deps.repoResolver();
    } catch (err) {
      logger.warn('remote changelog: repo resolver failed', { error: String(err) });
    }
    if (repo) {
      const fetched = await this.fetchRemote(repo, cached);
      if (fetched) return fetched;
    }
    if (cached) {
      return { source: 'cache', content: cached.content, fetchedAt: cached.fetchedAt, stale: true };
    }
    const local = await this.readLocal();
    if (local !== null) return { source: 'local', content: local };
    throw new Error('无法读取更新日志');
  }

  private async fetchRemote(
    repo: { owner: string; repo: string },
    cached: ChangelogCacheEntry | null,
  ): Promise<RemoteChangelogResult | null> {
    const url = `https://raw.githubusercontent.com/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.repo)}/main/CHANGELOG.md`;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    const maybeUnref = timeout as unknown as { unref?: () => void };
    maybeUnref.unref?.();
    try {
      const headers: Record<string, string> = {};
      if (cached?.etag) headers['If-None-Match'] = cached.etag;
      const fetchImpl = this.deps.fetchImpl ?? fetchCompat;
      const res = await fetchImpl(url, { headers, signal: controller.signal });
      const fetchedAt = new Date(this.now()).toISOString();
      if (res.status === 304 && cached) {
        // Content unchanged — refresh the freshness timestamp.
        await this.writeCache({ ...cached, fetchedAt });
        return { source: 'remote', content: cached.content, fetchedAt };
      }
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const text = await res.text();
      if (Buffer.byteLength(text, 'utf8') > CHANGELOG_MAX_BYTES) {
        throw new Error('CHANGELOG 超过大小上限');
      }
      if (!text.includes('## [')) {
        throw new Error('响应内容不是有效 CHANGELOG');
      }
      const etag = res.headers?.get?.('etag') ?? undefined;
      await this.writeCache({ etag, fetchedAt, content: text });
      return { source: 'remote', content: text, fetchedAt };
    } catch (err) {
      logger.warn('remote changelog fetch failed', { error: String(err) });
      return null;
    } finally {
      clearTimeout(timeout);
    }
  }

  private get cachePath(): string {
    const base = this.deps.userDataDir ?? app.getPath('userData');
    return path.join(base, CHANGELOG_CACHE_FILE);
  }

  private async readCache(): Promise<ChangelogCacheEntry | null> {
    try {
      const raw = await fs.readFile(this.cachePath, 'utf-8');
      const parsed: unknown = JSON.parse(raw);
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return null;
      const entry = parsed as { etag?: unknown; fetchedAt?: unknown; content?: unknown };
      if (
        typeof entry.content !== 'string' ||
        typeof entry.fetchedAt !== 'string' ||
        Number.isNaN(Date.parse(entry.fetchedAt))
      ) {
        return null;
      }
      return {
        etag: typeof entry.etag === 'string' ? entry.etag : undefined,
        fetchedAt: entry.fetchedAt,
        content: entry.content,
      };
    } catch {
      return null;
    }
  }

  private async writeCache(entry: ChangelogCacheEntry): Promise<void> {
    try {
      const target = this.cachePath;
      const tmp = `${target}.${process.pid}.tmp`;
      await fs.writeFile(tmp, JSON.stringify(entry), { encoding: 'utf-8', mode: 0o600 });
      await fs.rename(tmp, target);
    } catch (err) {
      // Cache write failure only costs a future refetch — never fail the read.
      logger.warn('remote changelog: cache write failed', { error: String(err) });
    }
  }

  private async readLocal(): Promise<string | null> {
    try {
      return await this.deps.localReader();
    } catch {
      return null;
    }
  }
}
