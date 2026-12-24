import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import { applyRendererPerfTier, initRendererPerfTier, resolveRendererPerfTier } from '../perfTier';

function fakeDoc(): { documentElement: { dataset: Record<string, string> } } {
  return { documentElement: { dataset: {} } };
}

describe('perfTier（§248 渲染性能档）', () => {
  it('resolveRendererPerfTier：仅显式 software 为软件档，缺省/硬件/web → hardware', () => {
    expect(resolveRendererPerfTier(undefined)).toBe('hardware');
    expect(resolveRendererPerfTier(null)).toBe('hardware');
    expect(resolveRendererPerfTier({})).toBe('hardware');
    expect(resolveRendererPerfTier({ perfTier: 'hardware' })).toBe('hardware');
    expect(resolveRendererPerfTier({ perfTier: 'software' })).toBe('software');
  });

  it('applyRendererPerfTier：software 写 dataset.perf，hardware 清除且 null 安全', () => {
    const root = { dataset: {} as Record<string, string> };
    applyRendererPerfTier(root as unknown as HTMLElement, 'software');
    expect(root.dataset.perf).toBe('software');
    applyRendererPerfTier(root as unknown as HTMLElement, 'hardware');
    expect(root.dataset.perf).toBeUndefined();
    expect(() => applyRendererPerfTier(null, 'software')).not.toThrow();
  });

  it('initRendererPerfTier：software 写 html[data-perf]，hardware 不设属性', () => {
    const softDoc = fakeDoc();
    expect(initRendererPerfTier(softDoc as unknown as Document, { perfTier: 'software' })).toBe(
      'software',
    );
    expect(softDoc.documentElement.dataset.perf).toBe('software');

    const hwDoc = fakeDoc();
    expect(initRendererPerfTier(hwDoc as unknown as Document, { perfTier: 'hardware' })).toBe(
      'hardware',
    );
    expect(hwDoc.documentElement.dataset.perf).toBeUndefined();
  });

  it('initRendererPerfTier：无 document / 无 electronAPI 时不抛错', () => {
    expect(initRendererPerfTier(undefined, undefined)).toBe('hardware');
    const doc = fakeDoc();
    expect(initRendererPerfTier(doc as unknown as Document, undefined)).toBe('hardware');
    expect(doc.documentElement.dataset.perf).toBeUndefined();
  });
});

describe('index.css 软件性能档规则（§248）', () => {
  const css = readFileSync(join(process.cwd(), 'src/index.css'), 'utf-8');

  it('定义 backdrop-filter 变量与软件档覆写为 none（sm/md/xs 全覆盖）', () => {
    expect(css).toContain('--sage-backdrop-filter-sm: blur(4px);');
    expect(css).toContain('--sage-backdrop-filter-md: blur(8px);');
    expect(css).toContain('--sage-backdrop-filter-xs: blur(1px);');
    const block = /html\[data-perf='software'\]\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
    expect(block).toContain('--sage-backdrop-filter-sm: none;');
    expect(block).toContain('--sage-backdrop-filter-md: none;');
    expect(block).toContain('--sage-backdrop-filter-xs: none;');
    expect(css).toContain('.sage-backdrop-sm');
    expect(css).toContain('.sage-backdrop-md');
    expect(css).toContain('.sage-backdrop-xs');
  });

  it('软件档关闭动画/过渡、停掉无限循环并给消息项启用 content-visibility', () => {
    expect(css).toMatch(
      /html\[data-perf='software'\] \*,\s*html\[data-perf='software'\] \*::before,\s*html\[data-perf='software'\] \*::after\s*\{[^}]*animation-duration:\s*0\.01ms !important;[^}]*animation-iteration-count:\s*1 !important;[^}]*transition-duration:\s*0\.01ms !important;/,
    );
    const cv = /html\[data-perf='software'\] \.sage-cv-item\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
    expect(cv).toContain('content-visibility: auto;');
    expect(cv).toContain('contain-intrinsic-size: auto 160px;');
    // 设置页搜索锚点高亮退化为静态底色（避免被 0.01ms 动画降级打空）
    const flash =
      /html\[data-perf='software'\] \.settings-anchor-flash\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
    expect(flash).toContain('animation: none;');
    expect(flash).toContain('background-color: rgba(var(--color-primary-rgb), 0.14);');
  });

  it('src 下非测试源码无 Tailwind backdrop-blur 残留，6 处已迁移 sage-backdrop-*', () => {
    const root = join(process.cwd(), 'src');
    const entries = readdirSync(root, { recursive: true, withFileTypes: true });
    const offenders: string[] = [];
    for (const entry of entries) {
      if (!entry.isFile()) continue;
      const parentPath = (entry as { parentPath?: string }).parentPath ?? '';
      const full = join(parentPath, entry.name);
      if (!/\.(tsx?|css)$/.test(entry.name)) continue;
      if (full.includes('__tests__') || /\.test\./.test(entry.name)) continue;
      const src = readFileSync(full, 'utf-8');
      if (src.includes('backdrop-blur')) offenders.push(full);
    }
    expect(offenders).toEqual([]);

    const sites = [
      'src/widgets/chat/ShikiCodeBlock.tsx',
      'src/widgets/chat/ContextMeter.tsx',
      'src/widgets/chat/SessionUsageBadge.tsx',
      'src/pages/settings/Settings.tsx',
      'src/features/research-workspace/components/PipelineProgress.tsx',
    ];
    for (const f of sites) {
      const src = readFileSync(join(process.cwd(), f), 'utf-8');
      expect(src, f).toContain('sage-backdrop-');
    }
  });

  it('接线：Message 根节点带 sage-cv-item；入口/主进程已接 perfTier 链路', () => {
    const message = readFileSync(join(process.cwd(), 'src/widgets/chat/Message.tsx'), 'utf-8');
    expect(message).toContain('sage-cv-item');
    // 挂在已有 mb-5 的 Message 根节点上（而非新建包装层），避免 BFC 改变 margin 折叠间距
    expect(message).toMatch(/sage-cv-item flex gap-3 mb-5/);

    const entry = readFileSync(join(process.cwd(), 'src/main.tsx'), 'utf-8');
    expect(entry).toContain('initRendererPerfTier()');
    const mainSrc = readFileSync(join(process.cwd(), 'electron/main.ts'), 'utf-8');
    expect(mainSrc).toContain(
      'buildRendererAdditionalArguments(isDemoProcess(), gpuDecision.hardwareAcceleration)',
    );
    const preloadSrc = readFileSync(join(process.cwd(), 'electron/preload.ts'), 'utf-8');
    // sandboxed preload 不能相对 require：内联 argv 字面量（与 demoMode 同款）
    expect(preloadSrc).toContain(`process.argv.includes('--sage-perf-tier=software')`);
  });
});
