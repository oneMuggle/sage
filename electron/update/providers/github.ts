// electron/update/providers/github.ts
import type { UpdateProvider, NormalisedRelease, ProviderChannel } from './base';
import type { GithubConfig } from '../providerConfig';
import { ProviderError } from './genericHttp';
<<<<<<< HEAD
import { fetchUpdate as fetchCompat } from '../request';
=======
import { fetchCompat } from '../../fetchCompat';
>>>>>>> origin/main
import { logger } from '../../logger';

const CHANNELS: ProviderChannel[] = [
  { id: 'stable', label: 'Stable', description: '正式版（pre=false）' },
  { id: 'beta', label: 'Beta', description: '预发布（pre=true）' },
  { id: 'alpha', label: 'Alpha', description: '预发布（pre=true）' },
];

export function createGithubReleasesProvider(config: {
  id: string;
  displayName: string;
  config: GithubConfig;
}): UpdateProvider {
  const { id, displayName, config: cfg } = config;
  const headers: Record<string, string> = { Accept: 'application/vnd.github+json' };
  if (cfg.token) headers.Authorization = `Bearer ${cfg.token}`;

  // Validate excludeTagPatterns regex at construction time
  const validExcludePatterns: RegExp[] = [];
  for (const pattern of cfg.excludeTagPatterns ?? []) {
    try {
      validExcludePatterns.push(new RegExp(pattern));
    } catch (e) {
      logger.warn(`[github] Invalid excludeTagPatterns regex: ${pattern}`, { error: String(e) });
    }
  }

  return {
    type: 'github',
    id,
    displayName,
    channels: CHANNELS,

    async checkForUpdates(channel, opts) {
      const wantPrerelease = cfg.channelMap[channel] ?? false;
      // Unified list endpoint - GitHub returns releases sorted by created_at desc
      const url = `https://api.github.com/repos/${cfg.owner}/${cfg.repo}/releases?per_page=10`;
      const res = await fetchCompat(url, { headers, signal: opts?.signal });

      if (res.status === 403) {
        const remaining = res.headers.get('X-RateLimit-Remaining');
        if (remaining === '0') {
          return null; // Rate limited - silently return no update
        }
        throw new ProviderError(`凭证无效或限流（HTTP 403）`, 403);
      }
      if (res.status === 401) {
        throw new ProviderError(`凭证无效（HTTP 401）`, 401);
      }
      if (res.status === 404) {
        throw new ProviderError(`仓库不存在：${cfg.owner}/${cfg.repo}`, 404);
      }
      if (!res.ok) {
        throw new ProviderError(`GitHub 返回 HTTP ${res.status}`, res.status);
      }

      const data: unknown = await res.json();
      if (!Array.isArray(data)) return null;

      // Filter by tag exclusion patterns
      const afterExclude = data.filter((r): r is GithubReleaseRaw => {
        if (typeof r !== 'object' || r === null) return false;
        const tagName = (r as GithubReleaseRaw).tag_name ?? '';
        return !validExcludePatterns.some((re) => re.test(tagName));
      });

      // Filter by prerelease flag
      const candidates = wantPrerelease
        ? afterExclude // Include all (prerelease + stable)
        : afterExclude.filter((r) => r.prerelease !== true); // Only non-prerelease

      // Take first candidate (GitHub API already sorted by created_at desc)
      const release = candidates[0] ?? null;
      if (!release) return null;
      return normalise(release, channel);
    },

    async downloadAsset(release, assetId, opts) {
      const asset = release.assets.find((a) => a.id === assetId);
      if (!asset) throw new ProviderError(`Asset 不存在：${assetId}`, 404);
      const res = await fetchCompat(asset.downloadUrl, { signal: opts?.signal });
      if (!res.ok) {
        throw new ProviderError(`下载失败 HTTP ${res.status}`, res.status);
      }
      const buf = Buffer.from(await res.arrayBuffer());
      const fs = await import('node:fs/promises');
      const pathMod = await import('node:path');
      // 2026-12-22: 落点改 userData/update-cache —— 相对路径 cache/ 依赖 cwd
      // 可写，打包后 cwd 可能落在只读安装目录（Program Files）导致下载失败。
      const { app } = await import('electron');
      const cacheDir = pathMod.join(app.getPath('userData'), 'update-cache');
      const filePath = pathMod.join(cacheDir, `sage-update-${release.version}.tmp`);
      await fs.mkdir(cacheDir, { recursive: true });
      await fs.writeFile(filePath, buf);
      opts?.onProgress?.(buf.length, buf.length);
      return filePath;
    },

    async ping(opts) {
      const start = Date.now();
      try {
        const res = await fetchCompat(`https://api.github.com/repos/${cfg.owner}/${cfg.repo}`, {
          headers,
          signal: opts?.signal,
        });
        return { ok: res.ok, latencyMs: Date.now() - start };
      } catch (e: unknown) {
        return {
          ok: false,
          latencyMs: Date.now() - start,
          error: e instanceof Error ? e.message : String(e),
        };
      }
    },
  };
}

interface GithubReleaseRaw {
  tag_name?: string;
  name?: string;
  published_at?: string;
  body?: string;
  prerelease?: boolean;
  assets?: Array<{
    id: number;
    name: string;
    size: number;
    browser_download_url: string;
    digest?: string; // "sha256:<hex>"
  }>;
}

function normalise(release: GithubReleaseRaw, channel: string): NormalisedRelease {
  const platformKey =
    process.platform === 'win32' ? '.exe' : process.platform === 'darwin' ? '.dmg' : '.AppImage';

  // Filter assets by platform
  const platformAssets = (release.assets ?? []).filter(
    (a) => a.name.endsWith(platformKey) || a.name.includes('Setup'),
  );

  // Rank assets: prefer full version > variant > latest alias
  const ranked = rankAssets(platformAssets);

  const assets = ranked.map((a) => {
    // Parse digest field: "sha256:<hex>"
    const digest = a.digest ?? '';
    const m = /^sha256:([0-9a-f]{64})$/i.exec(digest);
    return {
      id: String(a.id),
      name: a.name,
      size: a.size,
      downloadUrl: a.browser_download_url,
      checksum: m ? { algo: 'sha256' as const, value: m[1] } : undefined,
    };
  });

  return {
    version: (release.tag_name ?? release.name ?? '').replace(/^v/, ''),
    channel,
    publishedAt: release.published_at ?? '',
    releaseNotes: release.body,
    assets,
    raw: release,
  };
}

/**
 * Rank assets by preference:
 * 0: Full version (contains version number, no -core/-cython, no -latest)
 * 1: Variant (contains version number, has -core or -cython)
 * 2: Latest alias (contains -latest)
 */
function rankAssets<T extends { name: string }>(assets: T[]): T[] {
  const versionPattern = /\d+\.\d+\.\d+/;
  const variantPattern = /-(core|cython)/i;
  const latestPattern = /-latest/i;

  return [...assets].sort((a, b) => {
    const scoreA = getAssetScore(a.name, versionPattern, variantPattern, latestPattern);
    const scoreB = getAssetScore(b.name, versionPattern, variantPattern, latestPattern);
    return scoreA - scoreB;
  });
}

function getAssetScore(
  name: string,
  versionPattern: RegExp,
  variantPattern: RegExp,
  latestPattern: RegExp,
): number {
  const hasVersion = versionPattern.test(name);
  const isVariant = variantPattern.test(name);
  const isLatest = latestPattern.test(name);

  if (hasVersion && !isVariant && !isLatest) return 0; // Full version
  if (hasVersion && isVariant) return 1; // Variant
  if (isLatest) return 2; // Latest alias
  return 3; // Other
}
