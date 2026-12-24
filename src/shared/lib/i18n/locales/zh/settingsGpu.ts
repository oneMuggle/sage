// 「硬件加速（GPU 策略）」设置文案（2026-12-23，§247）。
export const zhSettingsGpu = {
  'settings.gpu.title': '硬件加速（GPU 渲染）',
  'settings.gpu.desc':
    '使用 GPU 渲染界面与动画（下次启动生效）。关闭后强制软件渲染（兼容性优先，适合 GPU 驱动异常或远程桌面场景）。',
  'settings.gpu.toggle': '启用硬件加速',
  'settings.gpu.loading': '正在读取 GPU 策略…',
  'settings.gpu.boot_status_enabled': '当前启动：硬件加速已启用',
  'settings.gpu.boot_status_disabled': '当前启动：软件渲染（硬件加速关闭）',
  'settings.gpu.env_override_enable':
    '检测到环境变量 SAGE_ENABLE_GPU，已强制启用硬件加速（环境变量优先）。',
  'settings.gpu.env_override_disable':
    '检测到环境变量 SAGE_DISABLE_GPU，已强制软件渲染（环境变量优先）。',
  'settings.gpu.auto_fallback':
    '上次启用硬件加速时异常退出，已自动回落到软件渲染。若确认崩溃与显卡无关，可重新开启。',
  'settings.gpu.restart_required': '更改将在下次启动生效。',
  'settings.gpu.restart_now': '立即重启',
  'settings.gpu.restarting': '正在重启…',
  'settings.gpu.reset_default': '恢复平台默认',
  'settings.gpu.load_failed': '读取 GPU 策略失败。',
  'settings.gpu.save_failed': '保存失败，请检查数据目录权限后重试。',
  'settings.gpu.retry': '重试',
};
