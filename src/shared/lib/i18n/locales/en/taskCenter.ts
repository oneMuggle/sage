export const enTaskCenter = {
  'taskCenter.section.title': 'Tasks',
  'taskCenter.section.empty': 'No tasks running',
  'taskCenter.section.more': '{count} more',

  'taskCenter.source.registry': 'Page task',
  'taskCenter.source.chat': 'Background chat',
  'taskCenter.source.lane': 'Orchestration',
  'taskCenter.source.subagent': 'Subagent',
  'taskCenter.source.run': 'Orchestration run',
  'taskCenter.source.goal': 'Idle goal',
  'taskCenter.source.todo': 'Todo',
  'taskCenter.source.scheduled': 'Scheduled task',
  'taskCenter.source.evolution': 'Evolution task',
  'taskCenter.source.off_peak': 'Idle task',
  'taskCenter.source.job': 'Background job',

  'taskCenter.group.active': 'Active',
  'taskCenter.group.failed': 'Failed',
  'taskCenter.group.finished': 'Finished',

  'taskCenter.action.cancel': 'Cancel task',
  'taskCenter.action.pause': 'Pause',
  'taskCenter.action.resume': 'Resume',
  'taskCenter.action.runNow': 'Run now',
  'taskCenter.action.clearFinished': 'Clear finished',
  'taskCenter.action.viewDetail': 'View details',

  'taskCenter.filter.all': 'All',

  // Drawers (batch 2E: job output / idle task detail)
  'taskCenter.jobDrawer.title': 'Job output',
  'taskCenter.jobDrawer.close': 'Close',
  'taskCenter.jobDrawer.empty': 'No output yet',
  'taskCenter.jobDrawer.lossy': 'Early output was truncated',
  'taskCenter.jobDrawer.terminate': 'Terminate job',
  'taskCenter.jobDrawer.terminating': 'Terminating…',
  // Batch 3C-J11: stalled badge on task cards (hover shows the specific reason)
  'taskCenter.job.stalled': 'Stalled',
  'taskCenter.job.stallReason.no_progress':
    'No new output for over 10 minutes — check or terminate the job',
  'taskCenter.job.stallReason.transport_dead':
    'Its output channel (mcp-stdio) has closed; the job is unlikely to make progress',
  'taskCenter.offPeakDrawer.title': 'Idle task details',
  'taskCenter.offPeakDrawer.close': 'Close',
  'taskCenter.offPeakDrawer.status': 'Status',
  'taskCenter.offPeakDrawer.session': 'Session',
  'taskCenter.offPeakDrawer.idleLevel': 'Required idle level',
  'taskCenter.offPeakDrawer.retry': 'Retries',
  'taskCenter.offPeakDrawer.waitReason': 'Wait reason',
  'taskCenter.offPeakDrawer.queuePosition': 'Queue position',
  'taskCenter.offPeakDrawer.nextEligibleAt': 'Next eligible',
  'taskCenter.offPeakDrawer.nextRetryAt': 'Next retry',
  'taskCenter.offPeakDrawer.createdAt': 'Created',
  'taskCenter.offPeakDrawer.startedAt': 'Started',
  'taskCenter.offPeakDrawer.completedAt': 'Completed',
  'taskCenter.offPeakDrawer.prompt': 'Prompt',
  'taskCenter.offPeakDrawer.error': 'Error',
  'taskCenter.offPeakDrawer.failureKind': 'Failure kind',
  'taskCenter.offPeakDrawer.failureKind.permanent':
    'Permanent failure (config/credential issue; retries will not help)',
  'taskCenter.offPeakDrawer.failureKind.dead_letter':
    'Dead letter (requeue to give it a fresh retry budget)',
  'taskCenter.offPeakDrawer.cancel': 'Cancel task',
  'taskCenter.offPeakDrawer.cancelling': 'Cancelling…',
  'taskCenter.offPeakDrawer.notFound': 'Task not found or expired',

  'taskCenter.page.title': 'Task Center',
  'taskCenter.page.subtitle': 'Everything running, waiting on you, or recently finished',
  'taskCenter.page.empty': 'No tasks right now',

  'taskCenter.badge.title': 'Task Center ({count} need attention)',
} as const;
