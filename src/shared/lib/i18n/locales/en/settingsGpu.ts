// "Hardware acceleration (GPU policy)" settings strings (2026-12-23, §247).
export const enSettingsGpu = {
  'settings.gpu.title': 'Hardware acceleration (GPU rendering)',
  'settings.gpu.desc':
    'Use the GPU to render the UI and animations (takes effect on next launch). When off, software rendering is forced for maximum compatibility (for broken GPU drivers or remote desktop).',
  'settings.gpu.toggle': 'Enable hardware acceleration',
  'settings.gpu.loading': 'Reading GPU policy…',
  'settings.gpu.boot_status_enabled': 'Current launch: hardware acceleration enabled',
  'settings.gpu.boot_status_disabled': 'Current launch: software rendering (GPU off)',
  'settings.gpu.env_override_enable':
    'SAGE_ENABLE_GPU detected — hardware acceleration is forced on (environment overrides settings).',
  'settings.gpu.env_override_disable':
    'SAGE_DISABLE_GPU detected — software rendering is forced (environment overrides settings).',
  'settings.gpu.auto_fallback':
    'Hardware acceleration was enabled last run and the app exited uncleanly, so it was automatically disabled. Re-enable it if the crash was unrelated to the GPU.',
  'settings.gpu.restart_required': 'Change takes effect on next launch.',
  'settings.gpu.restart_now': 'Restart now',
  'settings.gpu.restarting': 'Restarting…',
  'settings.gpu.reset_default': 'Reset to platform default',
  'settings.gpu.load_failed': 'Failed to read GPU policy.',
  'settings.gpu.save_failed': 'Save failed. Check data directory permissions and retry.',
  'settings.gpu.retry': 'Retry',
};
