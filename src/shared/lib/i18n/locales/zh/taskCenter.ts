// 侧边栏任务中心文案域（2026-11-09）。
// 独立分域 —— chatAndSider.ts 已在架构基线内（825 行），禁止再加键。
export const zhTaskCenter = {
  // 分区
  'taskCenter.section.title': '任务',
  'taskCenter.section.empty': '暂无正在进行的任务',
  'taskCenter.section.more': '还有 {count} 条',

  // 来源
  'taskCenter.source.registry': '页面任务',
  'taskCenter.source.chat': '后台会话',
  'taskCenter.source.lane': '编排',
  'taskCenter.source.subagent': '子代理',
  'taskCenter.source.run': '编排运行',
  'taskCenter.source.goal': '闲时目标',
  'taskCenter.source.todo': '待办',
  'taskCenter.source.scheduled': '定时任务',
  'taskCenter.source.evolution': '进化任务',
  'taskCenter.source.off_peak': '闲时任务',
  'taskCenter.source.job': '后台作业',

  // 分组
  'taskCenter.group.active': '进行中',
  'taskCenter.group.failed': '失败',
  'taskCenter.group.finished': '已完成',

  // 动作
  'taskCenter.action.cancel': '取消任务',
  'taskCenter.action.pause': '暂停',
  'taskCenter.action.resume': '恢复',
  'taskCenter.action.runNow': '立即运行',
  'taskCenter.action.clearFinished': '清除已完成',
  'taskCenter.action.viewDetail': '查看详情',

  // 筛选
  'taskCenter.filter.all': '全部',

  // 抽屉（批次 2E：作业输出 / 闲时任务详情）
  'taskCenter.jobDrawer.title': '作业输出',
  'taskCenter.jobDrawer.close': '关闭',
  'taskCenter.jobDrawer.empty': '暂无输出',
  'taskCenter.jobDrawer.lossy': '部分早期输出已截断',
  'taskCenter.jobDrawer.terminate': '终止作业',
  'taskCenter.jobDrawer.terminating': '终止中…',
  // 批次 3C-J11: 任务卡 stalled 徽章（悬停展示细分原因）
  'taskCenter.job.stalled': '已卡住',
  'taskCenter.job.stallReason.no_progress': '超过 10 分钟没有新输出，请检查或终止作业',
  'taskCenter.job.stallReason.transport_dead': '输出通道（mcp-stdio）已断开，作业很可能无法继续',
  'taskCenter.offPeakDrawer.title': '闲时任务详情',
  'taskCenter.offPeakDrawer.close': '关闭',
  'taskCenter.offPeakDrawer.status': '状态',
  'taskCenter.offPeakDrawer.session': '会话',
  'taskCenter.offPeakDrawer.idleLevel': '所需空闲级别',
  'taskCenter.offPeakDrawer.retry': '重试',
  'taskCenter.offPeakDrawer.waitReason': '等待原因',
  'taskCenter.offPeakDrawer.queuePosition': '队列位次',
  'taskCenter.offPeakDrawer.nextEligibleAt': '最早可运行',
  'taskCenter.offPeakDrawer.nextRetryAt': '下次重试',
  'taskCenter.offPeakDrawer.createdAt': '创建时间',
  'taskCenter.offPeakDrawer.startedAt': '开始时间',
  'taskCenter.offPeakDrawer.completedAt': '完成时间',
  'taskCenter.offPeakDrawer.prompt': '提示词',
  'taskCenter.offPeakDrawer.error': '错误',
  'taskCenter.offPeakDrawer.failureKind': '失败分类',
  'taskCenter.offPeakDrawer.failureKind.permanent': '永久失败（配置/凭证类，重试无意义）',
  'taskCenter.offPeakDrawer.failureKind.dead_letter': '已进入死信，可重新排队',
  'taskCenter.offPeakDrawer.cancel': '取消任务',
  'taskCenter.offPeakDrawer.cancelling': '取消中…',
  'taskCenter.offPeakDrawer.notFound': '任务不存在或已过期',

  // 页面
  'taskCenter.page.title': '任务中心',
  'taskCenter.page.subtitle': '所有正在运行、等待处理与最近完成的任务',
  'taskCenter.page.empty': '当前没有任务',

  // 角标
  'taskCenter.badge.title': '任务中心（{count} 项需关注）',
} as const;
