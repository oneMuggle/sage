// @vitest-environment node
//
// generate-release-notes.mjs 的解析/渲染单元测试（直接 import 导出函数，
// 不触碰仓库里的 CHANGELOG.md / release-notes/）。
import { describe, it, expect } from 'vitest';
import {
  parseChangelog,
  generateReleaseNotes,
  featureName,
} from '../generate-release-notes.mjs';

describe('generate-release-notes', () => {
  it('featureName 在中文破折号（——，无空格）处切分', () => {
    expect(
      featureName(
        '科研工作区灵活性 P1——素材探测入口建议 + 向前跳转/阶段性收尾 + 构思收敛判据 + 修订可配/早停/裁决',
      ),
    ).toBe('科研工作区灵活性 P1');
  });

  it('alpha.101 风格条目渲染为短标题 + 完整正文（不截断、不重复标题）', () => {
    const changelog = `# Changelog

## [v0.4.9-alpha.101] - 2026-12-27

### Added
- feat(research): 科研工作区灵活性 P1——素材探测入口建议 + 向前跳转/阶段性收尾 + 构思收敛判据 + 修订可配/早停/裁决 (#4060)

### Fixed
- fix(research): 修订推进 400 修复——REVISION 阶段默认推进 POST_INTEGRITY (#4057)
`;
    const entries = parseChangelog(changelog);
    expect(entries).toHaveLength(1);

    const notes = generateReleaseNotes(entries[0]);
    expect(notes).toContain(
      '### 科研工作区灵活性 P1\n科研工作区灵活性 P1——素材探测入口建议',
    );
    expect(notes).not.toContain('…');
    expect(notes).toContain('- 修订推进 400 修复——REVISION 阶段默认推进 POST_INTEGRITY。');
  });

  it('全角冒号与 ASCII 冒号都作为标题切分点', () => {
    expect(featureName('新工具箱：批量处理 PDF')).toBe('新工具箱');
    expect(featureName('新工具箱: 批量处理 PDF')).toBe('新工具箱');
  });
});
