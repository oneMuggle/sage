// 「数据存储位置」设置文案（2026-12-22，应用内数据目录迁移）。
export const enSettingsDataDir = {
  'settings.dataDir.title': 'Data storage location',
  'settings.dataDir.desc':
    'Where your user data lives: chats, settings, models, logs, plus skills, personas and global rules. Changing it requires restarting Sage.',
  'settings.dataDir.current_label': 'Data directory',
  'settings.dataDir.home_label': 'Config directory (.sage)',
  'settings.dataDir.badge_custom': 'Custom',
  'settings.dataDir.badge_default': 'Default',
  'settings.dataDir.loading': 'Loading data location…',
  'settings.dataDir.change': 'Change location…',
  'settings.dataDir.revert': 'Restore default location',
  'settings.dataDir.confirm': 'Confirm migration to: {path}',
  'settings.dataDir.confirm_button': 'Migrate',
  'settings.dataDir.cancel': 'Cancel',
  'settings.dataDir.migrating': 'Copying data — do not close the app…',
  'settings.dataDir.migrated':
    'Data copied to the new location. Restart Sage to apply. The old directory is kept as a backup and can be deleted manually.',
  'settings.dataDir.restart_now': 'Restart now',
  'settings.dataDir.restart_hint': 'Until you restart, Sage keeps using the old location.',
  'settings.dataDir.restarting': 'Restarting…',
  'settings.dataDir.pick_title': 'Choose the new Sage user data directory',
  'settings.dataDir.pick_button': 'Select',
  'settings.dataDir.env_override':
    'SAGE_USER_DATA_DIR is set — in-app changes are disabled (the environment variable wins).',
  'settings.dataDir.not_packaged':
    'In-app data location changes are only available in the installed Sage app.',
  'settings.dataDir.error.target-not-empty':
    'The target directory is not empty. Choose an empty or new directory.',
  'settings.dataDir.error.env-override':
    'SAGE_USER_DATA_DIR overrides the data directory; it cannot be changed here.',
  'settings.dataDir.error.in-flight': 'A migration is already running, please wait.',
  'settings.dataDir.error.same-as-current': 'The target directory is the current data directory.',
  'settings.dataDir.error.copy-failed': 'Copying data failed; the data location was not changed.',
  'settings.dataDir.error.not-packaged':
    'In-app data location changes are only available in the installed Sage app.',
  'settings.dataDir.error.invalid-target':
    'That directory cannot be used. Pick another location (not a system/install/home directory or their parent).',
};
