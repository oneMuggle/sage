// electron/update/__tests__/providers/github.test.ts
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as fs from 'fs/promises';
import * as path from 'path';

const { electronUserDataDir } = vi.hoisted(() => ({
  electronUserDataDir: '/tmp/sage-github-download-test',
}));
vi.mock('electron', () => ({
  app: {
    getPath: (name: string) => {
      if (name === 'userData') return electronUserDataDir;
      throw new Error(`Unknown path: ${name}`);
    },
  },
}));

import { createGithubReleasesProvider } from '../../../../electron/update/providers/github';

const fetchMock = vi.fn();

/** Synthetic sha256 digest for a 64-hex-char payload. */
const FAKE_SHA256 = 'a'.repeat(64);

describe('GitHubReleasesProvider', () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    fetchMock.mockReset();
    (global as unknown as { fetch: unknown }).fetch = fetchMock;
  });

  afterEach(() => {
    (global as unknown as { fetch: unknown }).fetch = originalFetch;
  });

  it('stable channel uses the unified /releases list endpoint and normalises version', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          name: '0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          body: 'notes',
          assets: [
            {
              id: 1,
              name: 'Sage-Setup-0.4.9.exe',
              size: 100,
              browser_download_url:
                'https://github.com/o/r/releases/download/v0.4.9/Sage-Setup-0.4.9.exe',
            },
          ],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { stable: false, beta: true, alpha: true },
        requireArtifactSignature: false,
      },
    });
    const r = await p.checkForUpdates('stable');
    expect(r?.version).toBe('0.4.9');
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/releases?'),
      expect.any(Object),
    );
  });

  it('stable channel excludes prereleases', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.5.0-alpha.1',
          published_at: '2026-09-10T00:00:00Z',
          prerelease: true,
          assets: [],
        },
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-01T00:00:00Z',
          prerelease: false,
          assets: [],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { stable: false, alpha: true },
        requireArtifactSignature: false,
      },
    });
    const r = await p.checkForUpdates('stable');
    expect(r?.version).toBe('0.4.9');
  });

  it('alpha channel includes prereleases', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.5.0-alpha.1',
          name: '0.5.0-alpha.1',
          published_at: '2026-09-10T00:00:00Z',
          prerelease: true,
          body: 'alpha notes',
          assets: [
            {
              id: 1,
              name: 'Sage-Setup-0.5.0-alpha.1.exe',
              size: 100,
              browser_download_url:
                'https://github.com/o/r/releases/download/v0.5.0-alpha.1/Sage-Setup.exe',
            },
          ],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        requireArtifactSignature: false,
      },
    });
    const r = await p.checkForUpdates('alpha');
    expect(r?.version).toBe('0.5.0-alpha.1');
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/\/releases(\?|$)/),
      expect.any(Object),
    );
  });

  it('excludeTagPatterns removes matching tags from the candidate list', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9-alpha.89-win7',
          published_at: '2026-11-29T00:00:00Z',
          prerelease: true,
          assets: [],
        },
        {
          tag_name: 'v0.4.9-alpha.89',
          published_at: '2026-11-28T00:00:00Z',
          prerelease: true,
          assets: [],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        excludeTagPatterns: ['-win7$'],
        requireArtifactSignature: false,
      },
    });
    const r = await p.checkForUpdates('alpha');
    expect(r?.version).toBe('0.4.9-alpha.89');
  });

  it('ignores invalid excludeTagPatterns regex instead of throwing', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          assets: [],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        excludeTagPatterns: ['(unclosed'],
        requireArtifactSignature: false,
      },
    });
    const r = await p.checkForUpdates('alpha');
    expect(r?.version).toBe('0.4.9');
  });

  it('populates checksum from the asset digest field', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          assets: [
            {
              id: 1,
              name: 'Sage-Setup-0.4.9.exe',
              size: 100,
              browser_download_url: 'https://github.com/o/r/dl/Sage-Setup-0.4.9.exe',
              digest: `sha256:${FAKE_SHA256}`,
            },
          ],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        requireArtifactSignature: true,
      },
    });
    const r = await p.checkForUpdates('alpha');
    expect(r?.assets[0]?.checksum).toEqual({ algo: 'sha256', value: FAKE_SHA256 });
  });

  it('omits checksum when the asset digest is absent or malformed', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          assets: [
            {
              id: 1,
              name: 'Sage-Setup-0.4.9.exe',
              size: 100,
              browser_download_url: 'https://github.com/o/r/dl/Sage-Setup-0.4.9.exe',
              digest: 'not-a-sha256',
            },
          ],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        requireArtifactSignature: true,
      },
    });
    const r = await p.checkForUpdates('alpha');
    expect(r?.assets[0]?.checksum).toBeUndefined();
  });

  it('ranks the full-version asset ahead of -core / -cython / -latest variants', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          assets: [
            {
              id: 1,
              name: 'Sage-Setup-latest.exe',
              size: 100,
              browser_download_url: 'https://github.com/o/r/dl/Sage-Setup-latest.exe',
            },
            {
              id: 2,
              name: 'Sage-Setup-0.4.9-win7-core.exe',
              size: 100,
              browser_download_url: 'https://github.com/o/r/dl/Sage-Setup-0.4.9-win7-core.exe',
            },
            {
              id: 3,
              name: 'Sage-Setup-0.4.9.exe',
              size: 100,
              browser_download_url: 'https://github.com/o/r/dl/Sage-Setup-0.4.9.exe',
            },
          ],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        requireArtifactSignature: false,
      },
    });
    const r = await p.checkForUpdates('alpha');
    expect(r?.assets.map((a) => a.name)).toEqual([
      'Sage-Setup-0.4.9.exe',
      'Sage-Setup-0.4.9-win7-core.exe',
      'Sage-Setup-latest.exe',
    ]);
  });

  it('returns null on 403 when the GitHub rate limit is exhausted', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: false,
      status: 403,
      headers: { get: () => '0' },
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { alpha: true },
        requireArtifactSignature: false,
      },
    });
    await expect(p.checkForUpdates('alpha')).resolves.toBeNull();
  });

  it('maps 401 to ProviderError with credential hint', async () => {
    fetchMock.mockResolvedValueOnce({ ok: false, status: 401 });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: {},
        requireArtifactSignature: false,
      },
    });
    await expect(p.checkForUpdates('stable')).rejects.toThrow(/凭证/);
  });

  it('maps 404 to repository-not-found error', async () => {
    fetchMock.mockResolvedValueOnce({ ok: false, status: 404 });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'missing',
        channelMap: {},
        requireArtifactSignature: false,
      },
    });
    await expect(p.checkForUpdates('stable')).rejects.toThrow(/仓库不存在/);
  });

  it('returns ok from ping when repo HEAD responds 200', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ full_name: 'o/r' }),
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: {},
        requireArtifactSignature: false,
      },
    });
    const ping = await p.ping();
    expect(ping.ok).toBe(true);
    expect(ping.latencyMs).toBeGreaterThanOrEqual(0);
  });

  it('omits Authorization header when token absent', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          assets: [],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { stable: true },
        requireArtifactSignature: false,
      },
    });
    await p.checkForUpdates('stable');
    const opts = fetchMock.mock.calls[0]?.[1] as { headers: Record<string, string> };
    expect(opts.headers.Authorization).toBeUndefined();
  });

  it('sends Bearer token when configured', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [
        {
          tag_name: 'v0.4.9',
          published_at: '2026-09-10T00:00:00Z',
          assets: [],
        },
      ],
    });
    const p = createGithubReleasesProvider({
      id: 'x',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        token: 'ghp_xxx',
        channelMap: { stable: true },
        requireArtifactSignature: false,
      },
    });
    await p.checkForUpdates('stable');
    const opts = fetchMock.mock.calls[0]?.[1] as { headers: Record<string, string> };
    expect(opts.headers.Authorization).toBe('Bearer ghp_xxx');
  });

  it('downloadAsset writes into userData/update-cache instead of cwd-relative cache/', async () => {
    await fs.rm(electronUserDataDir, { recursive: true, force: true });
    const bytes = Buffer.from('installer-bytes');
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      arrayBuffer: async () =>
        bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
    });
    const provider = createGithubReleasesProvider({
      id: 'p',
      displayName: 'GH',
      config: {
        owner: 'o',
        repo: 'r',
        channelMap: { stable: true },
        requireArtifactSignature: true,
      },
    });

    const filePath = await provider.downloadAsset(
      {
        version: '1.2.3',
        channel: 'stable',
        publishedAt: '2026-12-22T00:00:00Z',
        assets: [
          {
            id: '7',
            name: 'Sage-Setup-1.2.3.exe',
            size: bytes.length,
            downloadUrl: 'https://example.com/Sage-Setup-1.2.3.exe',
          },
        ],
      },
      '7',
    );

    expect(filePath).toBe(path.join(electronUserDataDir, 'update-cache', 'sage-update-1.2.3.tmp'));
    expect(await fs.readFile(filePath)).toEqual(bytes);
    await fs.rm(electronUserDataDir, { recursive: true, force: true });
  });
});
