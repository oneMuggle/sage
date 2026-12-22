// 「数据存储位置」设置文案（2026-12-22，应用内数据目录迁移）。
export const zhSettingsDataDir = {
  'settings.dataDir.title': '数据存储位置',
  'settings.dataDir.desc':
    '聊天记录、设置、模型、日志以及技能、人设与全局规则等用户数据的存放位置。更改位置后需重启 Sage 生效。',
  'settings.dataDir.current_label': '数据目录',
  'settings.dataDir.home_label': '配置目录（.sage）',
  'settings.dataDir.badge_custom': '自定义',
  'settings.dataDir.badge_default': '默认',
  'settings.dataDir.loading': '正在读取数据位置…',
  'settings.dataDir.change': '更改位置…',
  'settings.dataDir.revert': '恢复默认位置',
  'settings.dataDir.confirm': '确认迁移到：{path}',
  'settings.dataDir.confirm_button': '确认迁移',
  'settings.dataDir.cancel': '取消',
  'settings.dataDir.migrating': '正在复制数据，请勿关闭应用…',
  'settings.dataDir.migrated':
    '数据已复制到新位置，重启 Sage 后生效。原目录保留为备份，可手动删除。',
  'settings.dataDir.restart_now': '立即重启',
  'settings.dataDir.restart_hint': '未重启前 Sage 仍使用原位置。',
  'settings.dataDir.restarting': '正在重启…',
  'settings.dataDir.pick_title': '选择新的 Sage 用户数据目录',
  'settings.dataDir.pick_button': '选择',
  'settings.dataDir.env_override':
    '检测到环境变量 SAGE_USER_DATA_DIR，应用内更改已禁用（环境变量优先）。',
  'settings.dataDir.not_packaged': '仅安装版 Sage 支持应用内更改数据位置。',
  'settings.dataDir.error.target-not-empty': '目标目录非空，请选择空目录或尚不存在的目录。',
  'settings.dataDir.error.env-override': '环境变量 SAGE_USER_DATA_DIR 已覆盖数据目录，无法更改。',
  'settings.dataDir.error.in-flight': '已有迁移正在进行，请稍候。',
  'settings.dataDir.error.same-as-current': '目标目录与当前数据目录相同。',
  'settings.dataDir.error.copy-failed': '复制数据失败，未更改数据位置。',
  'settings.dataDir.error.not-packaged': '仅安装版 Sage 支持应用内更改数据位置。',
  'settings.dataDir.error.invalid-target':
    '目标目录不可用，请选择其他位置（不能是系统目录、安装目录、用户主目录或其上级）。',
};
