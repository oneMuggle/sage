// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as fs from 'fs/promises';
import * as os from 'os';
import * as path from 'path';

vi.mock('electron', () => ({
  app: { getPath: () => '/tmp/sage-remote-changelog-unused' },
}));

import {
  ChangelogService,
  CHANGELOG_CACHE_FILE,
  CHANGELOG_CACHE_TTL_MS,
  CHANGELOG_MAX_BYTES,
  type ChangelogServiceDeps,
} from '../../../electron/remoteChangelog';

const CHANGELOG_TEXT = '# Changelog\n\n## [v1.0.0] - 2026-12-01\n\n- feat(example): 示例\n';
const REPO = { owner: 'oneMuggle', repo: 'sage' };

function makeResponse(opts: { status?: number; body?: string; etag?: string }): {
  ok: boolean;
  status: number;
  text: () => Promise<string>;
  headers: { get: (name: string) => string | null };
} {
  const status = opts.status ?? 200;
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => opts.body ?? '',
    headers: {
      get: (name: string) => (name.toLowerCase() === 'etag' ? (opts.etag ?? null) : null),
    },
  };
}

describe('ChangelogService', () => {
  let userDataDir: string;
  let nowMs: number;

  beforeEach(async () => {
    userDataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'sage-changelog-'));
    nowMs = Date.parse('2026-12-22T10:00:00.000Z');
  });

  afterEach(async () => {
    await fs.rm(userDataDir, { recursive: true, force: true });
  });

  function makeService(overrides: Partial<ChangelogServiceDeps> = {}) {
    return new ChangelogService({
      repoResolver: async () => REPO,
      localReader: async () => 'LOCAL-CHANGELOG ## [v0.0.1] - 2026-01-01',
      userDataDir,
      now: () => nowMs,
      ...overrides,
    });
  }

  it('fetches from raw.githubusercontent.com and writes the cache', async () => {
    const fetchImpl = vi.fn(async () => makeResponse({ body: CHANGELOG_TEXT, etag: 'W/"e1"' }));
    const service = makeService({ fetchImpl: fetchImpl as never });

    const result = await service.getChangelog();

    expect(result.source).toBe('remote');
    expect(result.content).toBe(CHANGELOG_TEXT);
    expect(result.fetchedAt).toBe('2026-12-22T10:00:00.000Z');
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const [url] = fetchImpl.mock.calls[0] as unknown as [string];
    expect(url).toBe('https://raw.githubusercontent.com/oneMuggle/sage/main/CHANGELOG.md');
    const cached = JSON.parse(
      await fs.readFile(path.join(userDataDir, CHANGELOG_CACHE_FILE), 'utf-8'),
    ) as { etag?: string; fetchedAt: string; content: string };
    expect(cached.etag).toBe('W/"e1"');
    expect(cached.content).toBe(CHANGELOG_TEXT);
  });

  it('serves fresh cache within TTL without fetching', async () => {
    const fetchImpl = vi.fn(async () => makeResponse({ body: CHANGELOG_TEXT }));
    const service = makeService({ fetchImpl: fetchImpl as never });
    await service.getChangelog();

    nowMs += CHANGELOG_CACHE_TTL_MS - 1;
    const result = await service.getChangelog();

    expect(result.source).toBe('cache');
    expect(result.content).toBe(CHANGELOG_TEXT);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it('force=true bypasses the fresh-cache short circuit (manual refresh)', async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(makeResponse({ body: CHANGELOG_TEXT, etag: 'W/"e1"' }))
      .mockResolvedValueOnce(makeResponse({ status: 304 }));
    const service = makeService({ fetchImpl: fetchImpl as never });
    await service.getChangelog();

    // Still within TTL, but the user pressed refresh.
    const result = await service.getChangelog({ force: true });

    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(result.source).toBe('remote');
    expect(result.content).toBe(CHANGELOG_TEXT);
  });

  it('sends If-None-Match on TTL expiry and reuses cached content on 304', async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(makeResponse({ body: CHANGELOG_TEXT, etag: 'W/"e1"' }))
      .mockResolvedValueOnce(makeResponse({ status: 304 }));
    const service = makeService({ fetchImpl: fetchImpl as never });
    await service.getChangelog();

    nowMs += CHANGELOG_CACHE_TTL_MS + 1;
    const result = await service.getChangelog();

    expect(result.source).toBe('remote');
    expect(result.content).toBe(CHANGELOG_TEXT);
    expect(result.fetchedAt).toBe(new Date(nowMs).toISOString());
    const secondCallInit = fetchImpl.mock.calls[1]?.[1] as { headers?: Record<string, string> };
    expect(secondCallInit.headers?.['If-None-Match']).toBe('W/"e1"');
  });

  it('falls back to a stale cache when the remote fetch fails', async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(makeResponse({ body: CHANGELOG_TEXT }))
      .mockRejectedValueOnce(new Error('offline'));
    const service = makeService({ fetchImpl: fetchImpl as never });
    await service.getChangelog();

    nowMs += CHANGELOG_CACHE_TTL_MS + 1;
    const result = await service.getChangelog();

    expect(result.source).toBe('cache');
    expect(result.stale).toBe(true);
    expect(result.content).toBe(CHANGELOG_TEXT);
  });

  it('falls back to the bundled local changelog when no cache exists', async () => {
    const fetchImpl = vi.fn(async () => makeResponse({ status: 500 }));
    const service = makeService({ fetchImpl: fetchImpl as never });

    const result = await service.getChangelog();

    expect(result.source).toBe('local');
    expect(result.content).toContain('LOCAL-CHANGELOG');
  });

  it('rejects oversized responses and falls back to local', async () => {
    const huge = `${'x'.repeat(CHANGELOG_MAX_BYTES + 1)}\n## [v1] - 2026-01-01`;
    const fetchImpl = vi.fn(async () => makeResponse({ body: huge }));
    const service = makeService({ fetchImpl: fetchImpl as never });

    const result = await service.getChangelog();

    expect(result.source).toBe('local');
  });

  it('rejects responses that do not look like a changelog', async () => {
    const fetchImpl = vi.fn(async () => makeResponse({ body: '404: Not Found' }));
    const service = makeService({ fetchImpl: fetchImpl as never });

    const result = await service.getChangelog();

    expect(result.source).toBe('local');
  });

  it('skips the network entirely when the active provider is not GitHub', async () => {
    const fetchImpl = vi.fn();
    const service = makeService({
      repoResolver: async () => null,
      fetchImpl: fetchImpl as never,
    });

    const result = await service.getChangelog();

    expect(result.source).toBe('local');
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it('throws when remote, cache and local all fail', async () => {
    const service = makeService({
      repoResolver: async () => null,
      localReader: async () => null,
    });

    await expect(service.getChangelog()).rejects.toThrow('无法读取更新日志');
  });
});
