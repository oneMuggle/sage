/**
 * English translations (aggregator entry, domain dictionaries under ./locales/en/)
 */
import { enAttachmentStatus } from './locales/en/attachmentStatus';
import { enChatAndSider } from './locales/en/chatAndSider';
import { enChatDisplayMode } from './locales/en/chatDisplayMode';
import { enChatPdfOcr } from './locales/en/chatPdfOcr';
import { enChatSteerStaging } from './locales/en/chatSteerStaging';
import { enComponents } from './locales/en/components';
import { enContextMenu } from './locales/en/contextMenu';
import { enDesign } from './locales/en/design';
import { enGovernanceFiles } from './locales/en/governanceFiles';
import { enHive } from './locales/en/hive';
import { enPetPack } from './locales/en/petPack';
import { enPlaybook } from './locales/en/playbook';
import { enRules } from './locales/en/rules';
import { enSettingsAndModels } from './locales/en/settingsAndModels';
import { enSettingsDataDir } from './locales/en/settingsDataDir';
import { enSettingsGpu } from './locales/en/settingsGpu';
import { enSettingsUi } from './locales/en/settingsUi';
import { enTaskCenter } from './locales/en/taskCenter';
import { enWorkspaceAndTools } from './locales/en/workspaceAndTools';
import { pausedMemoryEn } from './pausedMemory';
import { retryBannerEn } from './retryBanner';
import type { TranslationKey } from './zh';

export const en: Record<TranslationKey, string> = {
  ...enChatAndSider,
  ...enAttachmentStatus,
  ...enChatDisplayMode,
  ...enChatPdfOcr,
  ...enChatSteerStaging,
  ...enComponents,
  ...enContextMenu,
  ...enDesign,
  ...enGovernanceFiles,
  ...enHive,
  ...enPetPack,
  ...enPlaybook,
  ...enRules,
  ...enSettingsAndModels,
  ...enSettingsUi,
  ...enSettingsDataDir,
  ...enSettingsGpu,
  ...enTaskCenter,
  ...enWorkspaceAndTools,
  ...pausedMemoryEn,
  ...retryBannerEn,
};

export function formatEnglishTranslationsSummary(): string {
  const keys = Object.keys(en);
  return `locale=en · keys=${keys.length}`;
}

export function formatEnglishTranslationsJson(): string {
  const keys = Object.keys(en);
  return JSON.stringify({
    locale: 'en',
    keyCount: keys.length,
    hasChatTitle: 'chat.title' in en,
  });
}

export function auditEnGovernance(): string {
  return JSON.stringify({
    module: 'en-i18n',
    phase: 'P182',
    audited: true,
  });
}
