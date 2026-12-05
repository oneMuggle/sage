/**
 * Domain route tables merged into COMMAND_ROUTES (electron/commands.ts).
 *
 * New IPC commands go into a domain file in this directory, not into commands.ts: that file is
 * the repo's most conflict-prone one, and the #857 regression (13 commands silently dropped when
 * a stale branch merged over it) came from exactly that. Each domain file exports a
 * `Record<string, CommandRoute>`; list it in DOMAIN_ROUTES below.
 *
 * Rules (enforced by electron/__tests__/ipc-contract.test.ts):
 *  - keys are unique across commands.ts and every file here — a later spread would otherwise
 *    silently override an earlier one;
 *  - files stay pure: relative imports only, so scripts/export-ipc-manifest.mjs can evaluate
 *    them without a bundler.
 */
import type { CommandRoute } from '../commands';
import { chatRoutes } from './chat';
import { feedbackRoutes } from './feedback';
import { literatureRoutes } from './literature';
import { researchIdeationRoutes } from './research_ideation';
import { researchPipelineRoutes } from './research_pipeline';
<<<<<<< HEAD
=======
import { researchWritingRoutes } from './research_writing';
>>>>>>> origin/main
import { peerReviewRoutes } from './peer_review';
import { revisionCoachRoutes } from './revision_coach';
import { integrationRoutes } from './integrations';
import { memoryRoutes } from './memory';
import { officeRoutes } from './office';
import { orchestrationRoutes } from './orchestration';
import { projectRoutes } from './projects';
import { playbookRoutes } from './playbooks';
import { promptRoutes } from './prompts';
import { rulesRoutes } from './rules';
import { sessionRoutes } from './sessions';
import { settingsRoutes } from './settings';
import { skillRoutes } from './skills';

export const DOMAIN_ROUTES: Record<string, CommandRoute> = {
  ...chatRoutes,
  ...sessionRoutes,
  ...memoryRoutes,
  ...settingsRoutes,
  ...skillRoutes,
  ...orchestrationRoutes,
  ...officeRoutes,
  ...projectRoutes,
  ...playbookRoutes,
  ...rulesRoutes,
  ...promptRoutes,
  ...integrationRoutes,
  ...feedbackRoutes,
  ...literatureRoutes,
  ...researchIdeationRoutes,
  ...researchPipelineRoutes,
<<<<<<< HEAD
=======
  ...researchWritingRoutes,
>>>>>>> origin/main
  ...peerReviewRoutes,
  ...revisionCoachRoutes,
};
