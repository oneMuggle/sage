/** 文献台阶梯判断的小工具（非组件模块，供 fast-refresh 友好拆分）。 */

import type { LiteratureStep } from '../../../../shared/api/literatureApi';

export function isTerminalDone(step: LiteratureStep | null): boolean {
  return (
    step?.kind === 'terminal' &&
    (step.terminal_state === 'done' || step.terminal_state === 'completed_degraded')
  );
}
