export type DisplayMode = 'verbose' | 'detail' | 'trace' | 'result';

export const DEFAULT_DISPLAY_MODE: DisplayMode = 'trace';

/** 密度降序（P2-3 四档化：新增 verbose「完整明细」）。 */
export const DISPLAY_MODE_VALUES: readonly DisplayMode[] = ['verbose', 'detail', 'trace', 'result'];

export function isValidDisplayMode(value: unknown): value is DisplayMode {
  return (
    typeof value === 'string' &&
    (value === 'verbose' || value === 'detail' || value === 'trace' || value === 'result')
  );
}
