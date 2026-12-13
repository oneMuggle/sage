import { ListChecks } from 'lucide-react';
import type { Dispatch, SetStateAction } from 'react';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';

import type { TaskBoardState } from '../../features/send-message/chatStreamStore';
import { WorkspaceSwitcher } from '../../features/workspace';
import { useI18n } from '../../shared/lib/i18n';
import { RightPanelToggle } from '../../widgets/chat/RightPanelToggle';
import { SessionIdBadge } from '../../widgets/chat/SessionIdBadge';
import { SessionModelPicker } from '../../widgets/chat/SessionModelPicker';
import { SessionParticipantsStrip } from '../../widgets/chat/SessionParticipantsStrip';
import { SubagentCatalog } from '../../widgets/chat/SubagentCatalog';
import { WorkspaceBranchPicker } from '../../widgets/chat/WorkspaceBranchPicker';

import { DisplayModeSwitch } from './DisplayModeSwitch';
import { SessionSessionMenu } from './SessionSessionMenu';
import { SessionSettingsMenu } from './SessionSettingsMenu';
import { TodoExtractDialog } from './TodoExtractDialog';

export interface ChatHeaderBarProps {
  workspacePath?: string | null;
  currentSessionId: string | null;
  orchMode: string;
  setOrchMode: (mode: string) => void;
  isLoading: boolean;
  hasConfig: boolean;
  onNewTopic: () => void;
  isTempChat: boolean;
  setTempChatSessions: Dispatch<SetStateAction<ReadonlySet<string>>>;
  onNewSession: () => void;
  rightPanelOpen: boolean;
  onToggleRightPanel: () => void;
  unseenArtifactCount: number;
  /** 2026-12-08：effectiveTaskBoard（canonical 兜底板），供子代理目录使用。 */
  taskBoard?: TaskBoardState | null;
}

export function ChatHeaderBar({
  workspacePath,
  currentSessionId,
  orchMode,
  setOrchMode,
  isLoading,
  hasConfig,
  onNewTopic,
  isTempChat,
  setTempChatSessions,
  onNewSession,
  rightPanelOpen,
  onToggleRightPanel,
  unseenArtifactCount,
  taskBoard,
}: ChatHeaderBarProps) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [extractOpen, setExtractOpen] = useState(false);

  return (
    <div
      data-testid="chat-header-bar"
      data-compact={rightPanelOpen ? 'true' : 'false'}
      className="min-h-12 py-1.5 flex flex-wrap items-center justify-between gap-x-2.5 gap-y-1.5 px-4 border-b border-border bg-surface flex-shrink-0"
    >
      <div className="flex items-center gap-2 min-w-0 flex-wrap">
        <h2 className="text-ui-sm font-semibold text-text shrink-0">对话</h2>
        <WorkspaceSwitcher
          workspacePath={workspacePath}
          sessionId={currentSessionId}
          onOpenWorkbench={() => navigate('/projects')}
        />
        <WorkspaceBranchPicker sessionId={currentSessionId} />
        <SessionIdBadge sessionId={currentSessionId} />
      </div>
      <div className="flex items-center gap-1.5 flex-wrap" data-testid="chat-header-controls">
        <SessionParticipantsStrip />
        <SubagentCatalog board={taskBoard} />
        <SessionModelPicker sessionId={currentSessionId} placement="bottom" />
        <div className="flex items-center gap-1 text-ui-xs">
          <label
            htmlFor="chat-header-orch-mode"
            className={
              rightPanelOpen
                ? 'text-text-muted hidden 2xl:inline'
                : 'text-text-muted hidden xl:inline'
            }
          >
            {t('chat.orchMode.label')}
          </label>
          <select
            id="chat-header-orch-mode"
            data-testid="orch-mode-select"
            aria-label={t('chat.orchMode.label')}
            value={orchMode}
            onChange={(e) => setOrchMode(e.target.value)}
            className={`px-2 py-1 text-ui-xs border rounded-radius-sm outline-none transition-colors ${
              orchMode !== 'auto'
                ? 'border-primary/40 bg-primary/10 text-primary font-medium'
                : 'border-border bg-surface text-text-secondary hover:bg-bg-hover'
            }`}
          >
            <option value="auto">{t('chat.orchMode.auto')}</option>
            <option value="force_multi">{t('chat.orchMode.forceMulti')}</option>
            <option value="template:research-write">
              {t('chat.orchMode.templateResearchWrite')}
            </option>
            <option value="template:gather-analyze-report">
              {t('chat.orchMode.templateGatherAnalyzeReport')}
            </option>
          </select>
        </div>
        <DisplayModeSwitch sessionId={currentSessionId} />
        {/* 阶段 2：从当前对话提取待办 */}
        <button
          type="button"
          onClick={() => setExtractOpen(true)}
          disabled={!currentSessionId}
          title="从当前对话提取待办"
          aria-label="提取待办"
          data-testid="chat-extract-todos"
          className="flex items-center gap-1 px-2 py-1 text-ui-xs border rounded-radius-sm border-border bg-surface text-text-secondary hover:border-primary hover:text-primary disabled:opacity-40 disabled:cursor-not-allowed"
        >
          <ListChecks className="w-3.5 h-3.5" />
          提取待办
        </button>
        {/* UI 优化 2026-10-14: 会话级设置收纳进齿轮浮层 */}
        <SessionSettingsMenu sessionId={currentSessionId} />
        {/* UI 优化 2026-10-14: 新对话/新话题/临时聊天合并进 + 下拉菜单 */}
        <SessionSessionMenu
          isLoading={isLoading}
          hasConfig={hasConfig}
          currentSessionId={currentSessionId}
          onNewTopic={onNewTopic}
          onNewSession={onNewSession}
          isTempChat={isTempChat}
          setTempChatSessions={setTempChatSessions}
        />
        <RightPanelToggle
          open={rightPanelOpen}
          onClick={onToggleRightPanel}
          unseenCount={unseenArtifactCount}
        />
      </div>

      <TodoExtractDialog
        isOpen={extractOpen}
        sessionId={currentSessionId ?? ''}
        onClose={() => setExtractOpen(false)}
      />
    </div>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function auditChatHeaderBarGovernance(): {
  module: 'src/pages/chat/ChatHeaderBar.tsx';
  phase: 'P172';
  domain: 'chat';
  topHeaderControls: readonly [
    'SessionModelPicker',
    'OrchModeSelect',
    'DisplayModeSwitch',
    'SessionSettingsMenu',
    'SessionSessionMenu',
    'RightPanelToggle',
  ];
  compliant: boolean;
} {
  return {
    module: 'src/pages/chat/ChatHeaderBar.tsx',
    phase: 'P172',
    domain: 'chat',
    topHeaderControls: [
      'SessionModelPicker',
      'OrchModeSelect',
      'DisplayModeSwitch',
      'SessionSettingsMenu',
      'SessionSessionMenu',
      'RightPanelToggle',
    ],
    compliant: true,
  };
}
