// 组装单站点产物：VitePress dist + 宣传页（landing 作为首页）
/* global console, process */
import {
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
} from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const docsSiteRoot = resolve(here, '..');
const repoRoot = resolve(docsSiteRoot, '..');
const marketing = join(repoRoot, 'docs', 'marketing');
const dist = join(docsSiteRoot, '.vitepress', 'dist');

function fail(message) {
  console.error(`[build-site] ${message}`);
  process.exit(1);
}

if (!existsSync(dist)) fail(`VitePress dist 不存在：${dist}（先运行 vitepress build）`);

copyFileSync(join(marketing, 'landing-page.html'), join(dist, 'index.html'));

for (const dir of ['css', 'js']) {
  cpSync(join(marketing, dir), join(dist, dir), { recursive: true });
}

// assets 与 VitePress 的 hash 资源同目录：逐文件合并，不做整目录覆盖
const marketingAssets = join(marketing, 'assets');
mkdirSync(join(dist, 'assets'), { recursive: true });
for (const name of readdirSync(marketingAssets)) {
  if (name === '.gitkeep') continue;
  cpSync(join(marketingAssets, name), join(dist, 'assets', name), { recursive: true });
}

copyFileSync(join(marketing, 'site-config.json'), join(dist, 'site-config.json'));

const indexHtml = readFileSync(join(dist, 'index.html'), 'utf8');
if (!indexHtml.includes('class="hero-cta')) {
  fail('dist/index.html 不是宣传页（缺少 hero-cta 标记）');
}

console.log('[build-site] 单站点组装完成：dist/index.html = 宣传页，文档在 guide/ develop/ reference/');
