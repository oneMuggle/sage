/**
 * Research ideation IPC command routes.
 *
 * 四个命令对应 backend/research_ideation/router.py 的四个端点。
 */
import type { CommandRoute } from '../commands';

export const researchIdeationRoutes: Record<string, CommandRoute> = {
  research_ideation_start: {
    method: 'POST',
    path: () => '/api/v1/research-ideation/start',
  },
  research_ideation_turn: {
    method: 'POST',
    path: () => '/api/v1/research-ideation/turn',
  },
  research_ideation_finalize: {
    method: 'POST',
    path: () => '/api/v1/research-ideation/finalize',
  },
  research_ideation_get: {
    method: 'GET',
    path: (args) => `/api/v1/research-ideation/${encodeURIComponent(String(args.session_id))}`,
  },
};
