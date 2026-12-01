/**
 * release-notes 文件名解析。
 *
 * CHANGELOG.md 的版本号带 `v` 前缀（如 `v0.4.9-alpha.89`），release-notes
 * 的文件名同样是 `v{version}.md`。这里把两边对齐，避免读取时拼出 `vv...md`。
 */

/** 任意形式的版本号 → release-notes 文件名。 */
export function releaseNotesFileName(version: string): string {
  const trimmed = version.trim();
  return trimmed.startsWith('v') ? `${trimmed}.md` : `v${trimmed}.md`;
}

/** release-notes 文件名 → 版本号（带 `v` 前缀）。非 release-notes 文件返回 null。 */
export function releaseNotesVersionFromFile(fileName: string): string | null {
  if (!fileName.startsWith('v') || !fileName.endsWith('.md')) return null;
  const version = fileName.slice(0, -3);
  return version.length > 1 ? version : null;
}
