import process from 'node:process'
import { defineConfig } from 'vitepress'

// '/' 是合并站点里的静态宣传页（非 VitePress 路由）；带 target="_self" 让
// VitePress 路由器跳过点击拦截，走整页加载。
const siteBase = process.env.SITE_BASE || '/sage/'

export default defineConfig({
  lang: 'zh-CN',
  title: 'Sage 文档',
  description:
    'Sage — 本地优先的记忆型 AI 桌面助手，能按格式要求直接交稿的 Office 写作代理。用户指南与开发者文档。',
  base: siteBase,
  lastUpdated: true,
  themeConfig: {
    nav: [
      { text: '首页', link: '/', target: '_self' },
      { text: '指南', link: '/guide/quickstart' },
      { text: '开发', link: '/develop/architecture' },
      { text: '参考', link: '/reference/config' },
      { text: 'GitHub', link: 'https://github.com/oneMuggle/sage' },
    ],
    logoLink: { link: siteBase, target: '_self' },
    sidebar: {
      '/guide/': [
        {
          text: '开始',
          items: [
            { text: '快速开始', link: '/guide/quickstart' },
            { text: '安装与平台', link: '/guide/installation' },
            { text: '模型与端点', link: '/guide/models' },
          ],
        },
        {
          text: '功能指南',
          items: [
            { text: 'Office 全链路', link: '/guide/office' },
            { text: '科研流水线', link: '/guide/research' },
            { text: '记忆系统', link: '/guide/memory' },
            { text: '知识库与 Wiki', link: '/guide/knowledge' },
            { text: '技能与 MCP', link: '/guide/skills' },
            { text: '多代理编排', link: '/guide/orchestration' },
            { text: '远程网关', link: '/guide/remote' },
            { text: '闲时目标', link: '/guide/goals' },
            { text: '定时任务与待办', link: '/guide/tasks' },
            { text: '专家（数字员工）', link: '/guide/specialists' },
            { text: '项目工作台', link: '/guide/workbench' },
            { text: '受控浏览器', link: '/guide/browser' },
            { text: '本地模型与 OCR', link: '/guide/local-models' },
            { text: '自建服务与内网部署', link: '/guide/selfhosted' },
            { text: '终端模式（Console）', link: '/guide/console' },
          ],
        },
        {
          text: '排障',
          items: [{ text: '故障排查', link: '/guide/troubleshooting' }],
        },
      ],
      '/develop/': [
        {
          text: '开发者文档',
          items: [
            { text: '架构总览', link: '/develop/architecture' },
            { text: '插件开发', link: '/develop/plugin' },
            { text: 'SKILL.md 编写', link: '/develop/skill-authoring' },
            { text: 'MCP 服务器接入', link: '/develop/mcp-server' },
            { text: '工具与权限模型', link: '/develop/tools-permissions' },
            { text: '贡献指南', link: '/develop/contributing' },
          ],
        },
      ],
      '/reference/': [
        {
          text: '参考',
          items: [
            { text: '配置参考', link: '/reference/config' },
            { text: 'CLI 参考', link: '/reference/cli' },
            { text: '深水区索引', link: '/reference/links' },
          ],
        },
      ],
    },
    search: {
      provider: 'local',
      options: {
        translations: {
          button: { buttonText: '搜索文档', buttonAriaLabel: '搜索文档' },
          modal: {
            displayDetails: '显示详情',
            resetButtonTitle: '清除查询',
            backButtonTitle: '关闭搜索',
            noResultsText: '没有找到结果',
            footer: {
              selectText: '选择',
              navigateText: '切换',
              closeText: '关闭',
            },
          },
        },
      },
    },
    socialLinks: [{ icon: 'github', link: 'https://github.com/oneMuggle/sage' }],
    editLink: {
      pattern: 'https://github.com/oneMuggle/sage/edit/main/docs-site/:path',
      text: '在 GitHub 上编辑此页',
    },
    outline: { level: [2, 3], label: '本页目录' },
    docFooter: { prev: '上一页', next: '下一页' },
    returnToTopLabel: '回到顶部',
    sidebarMenuLabel: '菜单',
    darkModeSwitchLabel: '主题',
    footer: {
      message: 'MIT License · Sage Project',
      copyright: '本地优先 · 渐进式自演化 · 透明可控',
    },
  },
})
