/**
 * sonner 直调棘轮守卫（2026-12-31，UI 去杂乱 P1 批次 B）。
 *
 * 背景：生产代码 108 个文件直接从 'sonner' import toast（517 处调用），
 * 无去重、无 tone 收敛、错误文案直出。新通知一律走 `shared/lib/notify`
 * （notify.success/error/info/warning，支持 dedupeKey 与 description）。
 *
 * 本守卫与 tailwindPalette.guard.test.ts 同族棘轮：生产源码里 import
 * 'sonner' 的文件集合必须是 BASELINE 的子集 —— 只降不升。存量文件迁移到
 * notify 后请从 BASELINE 删除；新文件不允许再直接 import 'sonner'。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const SRC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'src');

/** 2026-12-31 基线：108 个文件（含 ToastProvider 与 notify.ts 自身；只允许下调）。 */
const BASELINE = new Set<string>([
  'app/providers/ToastProvider.tsx', // Toaster 容器本体，必须直接 import sonner
  'shared/lib/notify.ts', // 统一通知封装本体，唯一允许的 toast 调用入口
  'components/PlanCard.tsx',
  'entities/autonomous-goals/goalStore.ts',
  'entities/evolution/evolutionRunStore.ts',
  'entities/todo/todoStore.ts',
  'features/browser/BrowserPanel.tsx',
  'features/browser/BrowserSessionStatus.tsx',
  'features/chat/useSessionMemoryPause.ts',
  'features/design/DesignCreateComposer.tsx',
  'features/design/DesignExportPanel.tsx',
  'features/design/DesignResourcesPanel.tsx',
  'features/design/DesignVersionPanel.tsx',
  'features/manage-settings/settingsStore.ts',
  'features/office/GenerateWorkspace.tsx',
  'features/office/OfficeDocumentList.tsx',
  'features/office/OfficeEditPreviewDialog.tsx',
  'features/office/OfficePreviewPanel.tsx',
  'features/office/OfficeSnapshotPanel.tsx',
  'features/office/PdfFormFillDialog.tsx',
  'features/office/rules/RuleExtractionDraft.tsx',
  'features/office/rules/RuleRefinePanel.tsx',
  'features/office/rules/RulesSubtabs.tsx',
  'features/office/rules/RulesWorkspace.tsx',
  'features/office/sidebar/useAiCapabilities.ts',
  'features/office/sidebar/useAuditSuggestions.ts',
  'features/presentation/PresentationDialog.tsx',
  'features/project-type/ConstraintManager.tsx',
  'features/rules/RulesExportDialog.tsx',
  'features/rules/RulesPanel.tsx',
  'features/rules/useRulesImport.ts',
  'features/scheduled/CreateTaskModal.tsx',
  'features/send-message/useChat.ts',
  'features/task-center/useTaskCenterActions.ts',
  'features/workspace/WorkspaceSwitcher.tsx',
  'pages/chat/PlanApprovalBar.tsx',
  'pages/chat/TodoExtractDialog.tsx',
  'pages/Chat.tsx',
  'pages/chat/useChatMessageActions.ts',
  'pages/governance/sections/ConversationsSection.tsx',
  'pages/governance/sections/SettingsSection.tsx',
  'pages/Office.tsx',
  'pages/Orchestration.tsx',
  'pages/ScheduledTasks.tsx',
  'pages/settings/BrowserAccountsSection.tsx',
  'pages/settings/BrowserExtensionSection.tsx',
  'pages/settings/BrowserSettingsSection.tsx',
  'pages/settings/BrowserUseSection.tsx',
  'pages/settings/MemoryKnowledgeTab.tsx',
  'pages/settings/MemoryTab.tsx',
  'pages/settings/ModelsTab.tsx',
  'pages/settings/NetworkCredentialsSection.tsx',
  'pages/settings/PromptTemplatesTab.tsx',
  'pages/settings/ProvidersManager.tsx',
  'pages/settings/SiteSessionsSection.tsx',
  'pages/settings/zotero/ZoteroSyncPanel.tsx',
  'pages/Skills.tsx',
  'pages/SpecialistDetail.tsx',
  'pages/Specialists.tsx',
  'pages/todo/TodoQuickAdd.tsx',
  'pages/Welcome.tsx',
  'shared/api/attachmentAutoIndex.ts',
  'shared/lib/clipboard.ts',
  'widgets/chat/AnswerVersionSwitcher.tsx',
  'widgets/chat/changes/ChangesSection.tsx',
  'widgets/chat/changes/FileChangeCard.tsx',
  'widgets/chat/ChatInput.tsx',
  'widgets/chat/ChatSessionNotices.tsx',
  'widgets/chat/OfficeRefChip.tsx',
  'widgets/chat/PermissionModeSwitch.tsx',
  'widgets/chat/progress/SessionRunHistory.tsx',
  'widgets/chat/progress/StatusBar.tsx',
  'widgets/chat/progress/TaskDetailView.tsx',
  'widgets/chat/progress/TaskTreeSection.tsx',
  'widgets/chat/SessionModelPicker.tsx',
  'widgets/chat/SessionParticipantsStrip.tsx',
  'widgets/chat/SessionSpecialistPicker.tsx',
  'widgets/chat/WorkspaceBranchPicker.tsx',
  'widgets/command/CommandPalette.tsx',
  'widgets/layout/Sidebar.tsx',
  'widgets/memory/archivedMemoryView.ts',
  'widgets/memory/MemoryBrowser.tsx',
  'widgets/memory/MemoryItemCard.tsx',
  'widgets/permission/ApprovalForm.tsx',
  'widgets/permission/RemoteApprovalBridge.tsx',
  'widgets/project/ProjectContextMenu.tsx',
  'widgets/question/QuestionForm.tsx',
  'widgets/question/QuestionnairePanel.tsx',
  'widgets/session/SessionItem.tsx',
  'widgets/settings/HooksCard.tsx',
  'widgets/settings/ProjectHooksPanel.tsx',
  'widgets/sidebar/sections/ConversationsSection.tsx',
  'widgets/sidebar/sections/ProjectExpandedPanels.tsx',
  'widgets/sidebar/sections/useProjectSectionData.ts',
  'widgets/skills/SkillAuditDrawer.tsx',
  'widgets/skills/SkillDetailDrawer.tsx',
  'widgets/skills/SkillDraftList.tsx',
  'widgets/specialists/GroupChatDialog.tsx',
  'widgets/specialists/KnowledgeBindingsEditor.tsx',
  'widgets/specialists/SpecialistAssetsDialog.tsx',
  'widgets/specialists/SpecialistWizard.tsx',
  'widgets/specialists/TemplateGalleryDialog.tsx',
  'widgets/specialists/VersionHistoryDialog.tsx',
  'widgets/system/EndpointStatusBanner.tsx',
  'widgets/welcome/WelcomeInputCard.tsx',
  'widgets/wiki/SourcesView.tsx',
  'widgets/wiki/WikiFileTree.tsx',
  'widgets/wiki/WikiQueuePanel.tsx',
]);

const SONNER_IMPORT = /^[ \t]*import\b[^\n]*\bfrom[ \t]*['"]sonner['"]/m;

function collectSourceFiles(dir: string, acc: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (entry !== '__tests__') collectSourceFiles(path, acc);
      continue;
    }
    if (/\.(ts|tsx)$/.test(entry) && !/\.test\./.test(entry) && !/\.spec\./.test(entry)) {
      acc.push(path);
    }
  }
  return acc;
}

describe('sonner 直调棘轮守卫', () => {
  it('生产源码直接 import sonner 的文件必须在基线名单内（只降不升）', () => {
    const offenders: string[] = [];
    for (const path of collectSourceFiles(SRC_DIR)) {
      if (!SONNER_IMPORT.test(readFileSync(path, 'utf8'))) continue;
      const rel = relative(SRC_DIR, path).split('\\').join('/');
      if (!BASELINE.has(rel)) offenders.push(rel);
    }
    expect(
      offenders,
      `新增了直接 import 'sonner' 的文件：${offenders.join(', ')}。` +
        '请改用 shared/lib/notify（notify.success/error/info/warning，支持 dedupeKey）。',
    ).toEqual([]);
  });
});
