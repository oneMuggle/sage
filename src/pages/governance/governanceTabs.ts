export type GovernanceTab = 'conversations' | 'knowledge' | 'rules' | 'settings';

export const GOVERNANCE_TABS: ReadonlyArray<{ id: GovernanceTab; label: string }> = [
  { id: 'conversations', label: '对话' },
  { id: 'knowledge', label: '知识' },
  { id: 'rules', label: '规则' },
  { id: 'settings', label: '设置' },
];

const LEGACY_TABS: Record<string, GovernanceTab> = {
  overview: 'conversations',
  playbook: 'rules',
  files: 'knowledge',
  references: 'knowledge',
};

export function parseGovernanceTab(raw: string | null | undefined): GovernanceTab {
  if (!raw) return 'conversations';
  if (GOVERNANCE_TABS.some((tab) => tab.id === raw)) return raw as GovernanceTab;
  return LEGACY_TABS[raw] ?? 'conversations';
}

export function governanceHref(projectId: string, tab: GovernanceTab): string {
  return `/projects/governance/${encodeURIComponent(projectId)}?tab=${tab}`;
}
