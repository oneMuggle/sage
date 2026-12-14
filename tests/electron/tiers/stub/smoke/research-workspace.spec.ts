/**
 * Smoke spec: research workspace (`/research`) navigation shell.
 *
 * Scope decisions:
 * - Verifies the 9 阶段工作区路由在没有打开任何项目的空态下渲染 ProjectPicker。
 *   该空态不调用流水线 API，因此 stub 后端无需实现 research_pipeline_* 命令。
 * - Verifies 「返回对话」跳回对话入口（无活动会话时 /chat 门禁重定向到 /welcome）。
 * - Does NOT exercise stage views / pipeline APIs — 这些由组件测试与后端路由测试覆盖。
 */
import { test, expect } from '@playwright/test';
import { launchElectronWithStub } from '../../../helpers/electron-launcher';

test('research workspace smoke: picker empty state and back navigation', async () => {
  const { app, page, stub } = await launchElectronWithStub();

  // 等待 SPA 首次挂载：index.html 的 8s 旧浏览器兜底面板会在 Vite 冷启动编译
  // 较慢时先出现，SPA 挂载后会自动移除；先等 #root 有子节点再导航。
  await page.waitForFunction(
    () => {
      const root = document.getElementById('root');
      return !!root && root.childElementCount > 0;
    },
    undefined,
    { timeout: 45_000 },
  );

  // HashRouter：直接用 hash 导航，不依赖 sidebar 折叠/分组展开状态。
  await page.evaluate(() => {
    window.location.hash = '#/research';
  });

  await expect(page.getByRole('heading', { name: '科研流水线' })).toBeVisible({ timeout: 15_000 });
  await expect(
    page.getByText('从选题构思到论文定稿，9 阶段流水线引导你的科研全过程。'),
  ).toBeVisible();
  await expect(page.getByRole('button', { name: '新建项目' })).toBeVisible();
  await expect(page.getByRole('button', { name: '返回对话' })).toBeEnabled();

  // 高级：手动输入项目 ID 仍可用（受控输入框，不触发 window.prompt）
  await page.getByRole('button', { name: '高级：手动输入项目 ID' }).click();
  await expect(page.getByPlaceholder('输入项目 ID（UUID）')).toBeVisible();
  await expect(page.getByRole('button', { name: '打开项目' })).toBeDisabled();

  await page.getByRole('button', { name: '返回对话' }).click();
  // 无活动会话时 /chat 的门禁会重定向到 /welcome；两种落地都视为通过。
  await expect(page).toHaveURL(/#\/(welcome|chat)/);

  await app.close();
  stub.stop();
});
