/**
 * 性能相关设置项搜索条目（2026-12-23，§247 GPU 策略）。
 *
 * 从 `settingsSearchEntries.ts` 拆出，保持主索引基线行数不增长。
 */

import type { SettingsSearchEntry } from './settingsSearchEntries';

export const PERF_SETTINGS_SEARCH_ENTRIES: SettingsSearchEntry[] = [
  {
    key: 'gpuAcceleration',
    tab: 'basic',
    label: '硬件加速',
    labelEn: 'Hardware acceleration',
    keywords: 'gpu hardware acceleration 硬件加速 显卡 渲染 软件渲染 性能 graphics',
  },
];
