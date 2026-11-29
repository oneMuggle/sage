// Browser-extension settings strings (split from chatAndSider.ts to keep the
// domain dictionary below the 800-line quality gate).
export const enChatAndSiderBrowserExtension = {
  'settings.network.extension': 'Everyday browser extension',
  'settings.network.extension.hint':
    'Share a signed-in tab from your own Chrome/Edge and Sage can use it directly. Stop sharing at any time.',
  'settings.network.extension.connected': 'Extension connected',
  'settings.network.extension.disconnected': 'Extension not connected',
  'settings.network.extension.shared': 'Using: {title} ({host})',
  'settings.network.extension.devices.empty': 'No browser extension paired yet.',
  'settings.network.extension.device.online': 'Online',
  'settings.network.extension.device.offline': 'Offline',
  'settings.network.extension.device.sharing': 'Sharing',
  'settings.network.extension.revoke': 'Revoke',
  'settings.network.extension.revoke.confirm':
    'This browser will need to pair again after revoking. Continue?',
  'settings.network.extension.revoked': 'Extension device revoked',
  'settings.network.extension.generate': 'Generate pairing code',
  'settings.network.extension.generating': 'Generating…',
  'settings.network.extension.code.title': 'Pairing code (valid for 5 minutes, single use)',
  'settings.network.extension.code.expired': 'This pairing code has expired. Generate a new one.',
  'settings.network.extension.code.base_url': 'Backend URL to enter in the extension',
  'settings.network.extension.code.copy': 'Copy',
  'settings.network.extension.code.copied': 'Pairing code copied',
  'settings.network.extension.install': 'Install steps',
  'settings.network.extension.install.step1':
    'Open chrome://extensions (edge://extensions in Edge) and enable Developer mode.',
  'settings.network.extension.install.step2':
    'Click "Load unpacked" and select the extension directory below.',
  'settings.network.extension.install.step3':
    'Open the extension popup, paste the pairing code; then click "Share this tab" on the target site.',
  'settings.network.extension.path': 'Extension directory',
  'settings.network.extension.path.fallback':
    'resources/extension/agent-bridge inside the install directory',
  'settings.network.extension.privacy':
    'The extension only operates the single tab you explicitly share; passwords and CAPTCHAs stay in your browser.',
  'settings.network.extension.error': 'Failed to read extension status: {error}',
  'settings.network.extension.generate_failed': 'Failed to generate pairing code: {error}',
  'settings.network.extension.revoke_failed': 'Failed to revoke device: {error}',

  // ─── Settings · Browser Selection ────────────────
  'settings.network.browser.title': 'Browser',
  'settings.network.browser.hint':
    'Select browser for browser_login. Uses system default when not selected.',
  'settings.network.browser.loading': 'Scanning available browsers…',
  'settings.network.browser.none_found':
    'No browser found. Install Chrome/Edge or set SAGE_BROWSER_PATH environment variable.',
  'settings.network.browser.load_failed': 'Failed to load the browser list. Please retry.',
  'settings.network.browser.retry': 'Retry',
  'settings.network.browser.embedded': 'Sage Embedded Browser',
  'settings.network.browser.embedded_hint':
    'Chromium bundled with Electron (some sites may be incompatible)',
  'settings.network.browser.system_default': 'System Default',
  'settings.network.browser.saved': 'Browser selection saved',
  'settings.network.browser.save_failed': 'Save failed',
  'settings.network.browser.reset': 'Reset to auto-detection',
  // 2026-11-20: browser session config (concurrency cap / LRU eviction)
  'settings.network.browser.max_sessions': 'Max concurrent instances',
  'settings.network.browser.max_sessions_hint':
    'Upper limit of simultaneous browser instances. Each uses ~150–300MB RAM; higher is more resource-intensive.',
  'settings.network.browser.max_sessions_low': '2 (low RAM)',
  'settings.network.browser.max_sessions_rec': '4 (recommended)',
  'settings.network.browser.max_sessions_high': '8 (high perf)',
  'settings.network.browser.lru_evict': 'Auto-evict least-recently-used',
  'settings.network.browser.lru_evict_hint':
    'When the cap is reached, close the least-recently-used instance (does not affect your everyday browser tabs).',
  'settings.network.browser.config_saved': 'Browser config saved',
  // 2026-11-20: browser instance panel (P1 status + P2 naming/quick-bind)
  'settings.network.browser.panel_title': 'Browser instances',
  'settings.network.browser.panel_empty': 'No active browser instances',
  'settings.network.browser.panel_hint': 'Click an instance to bind it to the current chat',
  'settings.network.browser.panel_bind': 'Bind',
  'settings.network.browser.panel_bound': 'Bound',
  'settings.network.browser.panel_owned_by_other': 'Other chat',
  'settings.network.browser.panel_account_switch': 'Switch account',
  'settings.network.browser.panel_rename': 'Rename',
  'settings.network.browser.panel_last_used': 'Last used',
  'settings.network.browser.rename_saved': 'Renamed',
  'settings.network.browser.status_dot_hint': 'Browser instances',
};
