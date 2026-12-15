import {
  MessageSquare,
  Brain,
  BookOpen,
  Settings,
  Bot,
  FolderPlus,
  Sparkles,
  Network,
  FileSpreadsheet,
  Swords,
  ListChecks,
  Clock,
  Boxes,
  HelpCircle,
  PanelRight,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

import type { TranslationKey } from '../../shared/lib/i18n';

/** 导航命令 */
export interface NavCommand {
  type: 'nav';
  path: string;
  label: string;
  /** 2026-12-15 (UI 优化批次 2 / P1-14): i18n 词典键（渲染时优先） */
  labelKey: TranslationKey;
  icon: LucideIcon;
}

/** 操作命令 */
export interface ActionCommand {
  type: 'action';
  id: string;
  label: string;
  description: string;
  labelKey: TranslationKey;
  descriptionKey: TranslationKey;
  icon: LucideIcon;
}

export type CommandItem = NavCommand | ActionCommand;

/** 导航命令配置 */
export const navCommands: NavCommand[] = [
  { type: 'nav', path: '/chat', label: '对话', labelKey: 'commandPalette.nav.chat', icon: MessageSquare },
  { type: 'nav', path: '/memory', label: '记忆', labelKey: 'commandPalette.nav.memory', icon: Brain },
  { type: 'nav', path: '/knowledge', label: '知识库', labelKey: 'commandPalette.nav.knowledge', icon: BookOpen },
  { type: 'nav', path: '/agents', label: '智能体', labelKey: 'commandPalette.nav.agents', icon: Bot },
  { type: 'nav', path: '/skills', label: '技能', labelKey: 'commandPalette.nav.skills', icon: Sparkles },
  // U10: sidebar 隐藏高级入口期间，命令面板作为发现路径（首次使用后解锁并固定到 sidebar）。
  { type: 'nav', path: '/orchestration', label: '编排', labelKey: 'commandPalette.nav.orchestration', icon: Network },
  { type: 'nav', path: '/arena', label: 'Arena 控制台', labelKey: 'commandPalette.nav.arena', icon: Swords },
  { type: 'nav', path: '/office', label: 'Office', labelKey: 'commandPalette.nav.office', icon: FileSpreadsheet },
  { type: 'nav', path: '/todos', label: '待办事项', labelKey: 'commandPalette.nav.todos', icon: ListChecks },
  { type: 'nav', path: '/scheduled', label: '定时任务', labelKey: 'commandPalette.nav.scheduled', icon: Clock },
  { type: 'nav', path: '/model-catalog', label: '模型目录', labelKey: 'commandPalette.nav.models', icon: Boxes },
  { type: 'nav', path: '/settings', label: '设置', labelKey: 'commandPalette.nav.settings', icon: Settings },
  { type: 'nav', path: '/help', label: '帮助', labelKey: 'commandPalette.nav.help', icon: HelpCircle },
];

/** 操作命令配置 */
export const actionCommands: ActionCommand[] = [
  {
    type: 'action',
    id: 'new-chat',
    label: '新建对话',
    description: '创建一个新的对话会话',
    labelKey: 'commandPalette.action.new-chat.label',
    descriptionKey: 'commandPalette.action.new-chat.desc',
    icon: MessageSquare,
  },
  {
    type: 'action',
    id: 'toggle-theme',
    label: '切换主题',
    description: '在亮色/暗色之间切换',
    labelKey: 'commandPalette.action.toggle-theme.label',
    descriptionKey: 'commandPalette.action.toggle-theme.desc',
    icon: Sparkles,
  },
  // 项目模块 P2 (2026-09-13): 命令面板登记项目入口（与侧边栏 + 同一链路）
  {
    type: 'action',
    id: 'add-project',
    label: '添加项目',
    description: '选择工作目录并登记为项目',
    labelKey: 'commandPalette.action.add-project.label',
    descriptionKey: 'commandPalette.action.add-project.desc',
    icon: FolderPlus,
  },
  // Phase 1 (2026-09-25): ZCode 启发优化——快速切换右侧面板（进度/产物/变更）
  {
    type: 'action',
    id: 'toggle-right-panel',
    label: '切换右侧面板',
    description: '打开或关闭右侧面板（进度/产物/变更）',
    labelKey: 'commandPalette.action.toggle-right-panel.label',
    descriptionKey: 'commandPalette.action.toggle-right-panel.desc',
    icon: PanelRight,
  },
  // 待办阶段 1（2026-11-17）：自然语言快速录入入口（/todos?quickadd=1）
  {
    type: 'action',
    id: 'add-todo',
    label: '快速添加待办',
    description: '用自然语言快速记录一条待办（明天下午3点 … !高 #标签）',
    labelKey: 'commandPalette.action.add-todo.label',
    descriptionKey: 'commandPalette.action.add-todo.desc',
    icon: ListChecks,
  },
];

export interface CommandItemsAuditInput {
  itemIds: string[];
  missingLabelCount: number;
  missingShortcutConflictCount: number;
}

export interface CommandItemsAuditReport {
  uniqueCommandCount: number;
  hasDuplicateIds: boolean;
  healthy: boolean;
  issueCodes: string[];
}

export function evaluateCommandItemsGovernanceAudit(
  input: CommandItemsAuditInput,
): CommandItemsAuditReport {
  const issueCodes: string[] = [];
  const normalizedIds = input.itemIds.map((id) => id.trim()).filter((id) => id.length > 0);
  const uniqueCommandCount = new Set(normalizedIds).size;
  const hasDuplicateIds = uniqueCommandCount !== normalizedIds.length;
  if (uniqueCommandCount === 0) {
    issueCodes.push('COMMAND_ITEMS_EMPTY');
  }
  if (hasDuplicateIds) {
    issueCodes.push('COMMAND_ITEMS_DUPLICATE_ID');
  }
  if (input.missingLabelCount > 0) {
    issueCodes.push('COMMAND_ITEMS_LABEL_MISSING');
  }
  if (input.missingShortcutConflictCount > 0) {
    issueCodes.push('COMMAND_ITEMS_SHORTCUT_CONFLICT');
  }
  return {
    uniqueCommandCount,
    hasDuplicateIds,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}
