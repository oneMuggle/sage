// electron/update/featureFlag.ts
import { app } from 'electron';

// Phase 3 T3.4 (2026-09): feature flag 全开. UI 默认启用; 仅在显式
// SAGE_EXPERIMENTAL_PROVIDERS=0 时关闭（紧急回滚 escape hatch）。
export const ENABLE_UPDATE_PROVIDERS_UI = (): boolean => {
  if (process.env.SAGE_EXPERIMENTAL_PROVIDERS === '0') return false;
  return true;
};

// Keep app import referenced for vitest env that does not stub electron;
// otherwise unused-import lint will complain in strict mode.
void app;

export const BUILTIN_GITHUB_CONFIG = {
  id: '__builtin__',
  type: 'github',
  displayName: 'Official (GitHub · oneMuggle/sage)',
  enabled: true,
  isDefault: false,
  createdAt: '',
  updatedAt: '',
  config: {
    owner: 'oneMuggle',
    repo: 'sage',
    channelMap: { stable: true, beta: true, alpha: true },
<<<<<<< HEAD
    excludeTagPatterns: ['^(?!.*-win7)'],
=======
    excludeTagPatterns: ['-win7$'],
>>>>>>> origin/main
    requireArtifactSignature: true,
  },
};
