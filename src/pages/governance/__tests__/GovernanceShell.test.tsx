import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { governance } = vi.hoisted(() => ({ governance: vi.fn() }));

vi.mock('../../../shared/lib/i18n', () => ({
  useI18n: () => ({ locale: 'zh', setLocale: vi.fn(), t: (key: string) => key }),
}));
vi.mock('../useGovernanceProject', () => ({ useGovernanceProject: governance }));
vi.mock('../sections/ConversationsSection', () => ({
  ConversationsSection: ({ onChangeTab }: { onChangeTab: (tab: string) => void }) => (
    <div data-testid="section-conversations">
      <button type="button" onClick={() => onChangeTab('settings')}>
        go-settings
      </button>
    </div>
  ),
}));
vi.mock('../sections/KnowledgeSection', () => ({
  KnowledgeSection: () => <div data-testid="section-knowledge" />,
}));
vi.mock('../sections/SettingsSection', () => ({
  SettingsSection: () => <div data-testid="section-settings" />,
}));
vi.mock('../../../features/rules/RulesPanel', () => ({
  RulesPanel: ({ projectId }: { projectId: string }) => (
    <div data-testid="section-rules">{projectId}</div>
  ),
}));

import { GovernanceShell, auditProjectGovernancePageGovernance } from '../GovernanceShell';

function makeGovernance() {
  return {
    project: {
      id: 'p-1',
      name: 'Sage',
      path: '/w/sage',
      projectType: 'coding',
      projectStage: 'development',
      detectedType: null,
      vcsMode: 'git',
      allowedPaths: [],
      createdAt: 1,
      lastOpenedAt: 2,
      sessionCount: 0,
      lastSessionId: null,
      bootstrapState: { applied: [], appliedAt: null },
    },
    milestones: [],
    profileEntries: [],
    activeProjectType: 'coding',
    bootstrapProgress: { steps: [], done: 0, total: 5 },
    upcomingDeadline: null,
    scaffoldResult: null,
    scaffolding: false,
    startingSession: false,
    savingPaths: false,
    newAllowedPath: '',
    setNewAllowedPath: vi.fn(),
    savingProfile: false,
    profileCategory: 'convention',
    setProfileCategory: vi.fn(),
    profileDraft: '',
    setProfileDraft: vi.fn(),
    reload: vi.fn(),
    reloadMilestones: vi.fn(),
    changeProjectType: vi.fn(),
    changeProjectStage: vi.fn(),
    changeVcsMode: vi.fn(),
    scaffold: vi.fn(),
    startSession: vi.fn(),
    addProfileEntry: vi.fn(),
    deleteProfileEntry: vi.fn(),
    addAllowedPath: vi.fn(),
    quickAddPresetPath: vi.fn(),
    removeAllowedPath: vi.fn(),
  };
}

function renderAt(url: string) {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/projects/governance/:projectId" element={<GovernanceShell />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  governance.mockReturnValue(makeGovernance());
});

describe('GovernanceShell', () => {
  it('renders four tabs and the conversations section by default', () => {
    renderAt('/projects/governance/p-1');
    for (const id of ['conversations', 'knowledge', 'rules', 'settings']) {
      expect(screen.getByTestId(`governance-tab-${id}`)).toBeInTheDocument();
    }
    expect(screen.getByTestId('section-conversations')).toBeInTheDocument();
    expect(screen.queryByTestId('governance-tab-overview')).not.toBeInTheDocument();
    expect(screen.queryByTestId('governance-tab-files')).not.toBeInTheDocument();
  });

  it('maps legacy ?tab=playbook deep links to the rules tab', () => {
    renderAt('/projects/governance/p-1?tab=playbook');
    expect(screen.getByTestId('governance-tab-rules').className).toContain('border-primary');
  });

  it('switches sections when a tab is clicked', () => {
    renderAt('/projects/governance/p-1');
    fireEvent.click(screen.getByTestId('governance-tab-knowledge'));
    expect(screen.getByTestId('section-knowledge')).toBeInTheDocument();
  });

  it('maps the legacy files tab to knowledge', () => {
    renderAt('/projects/governance/p-1?tab=files');
    expect(screen.getByTestId('governance-tab-knowledge').className).toContain('border-primary');
  });

  it('renders the rules panel on the rules tab', () => {
    renderAt('/projects/governance/p-1?tab=rules');
    expect(screen.getByTestId('section-rules').textContent).toBe('p-1');
  });

  it('redirects the legacy knowledge=rules deep link to the rules tab', () => {
    renderAt('/projects/governance/p-1?tab=knowledge&knowledge=rules');
    expect(screen.getByTestId('section-rules').textContent).toBe('p-1');
    expect(screen.queryByTestId('section-knowledge')).toBeNull();
  });

  it('shows the empty state when the project is missing', () => {
    governance.mockReturnValue({ ...makeGovernance(), project: null });
    renderAt('/projects/governance/p-1');
    expect(screen.getByTestId('governance-loading')).toBeInTheDocument();
  });

  it('科研工作台 button routes to /research?project=<id> for research projects', () => {
    function LocationProbe() {
      const loc = useLocation();
      return <div data-testid="research-route">{loc.pathname + loc.search}</div>;
    }
    const result = makeGovernance();
    result.project.projectType = 'research';
    governance.mockReturnValue(result);
    render(
      <MemoryRouter initialEntries={['/projects/governance/p-1']}>
        <Routes>
          <Route path="/projects/governance/:projectId" element={<GovernanceShell />} />
          <Route path="/research" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByTestId('governance-research-cta'));
    expect(screen.getByTestId('research-route').textContent).toBe('/research?project=p-1');
  });

  it('hides 科研工作台 button for non-research projects', () => {
    renderAt('/projects/governance/p-1');
    expect(screen.queryByTestId('governance-research-cta')).not.toBeInTheDocument();
  });
});

describe('auditProjectGovernancePageGovernance', () => {
  it('declares the new four-tab layout', () => {
    const audit = auditProjectGovernancePageGovernance();
    expect(audit.tabs).toEqual(['conversations', 'knowledge', 'rules', 'settings']);
    expect(audit.module).toBe('src/pages/governance/GovernanceShell.tsx');
  });
});
