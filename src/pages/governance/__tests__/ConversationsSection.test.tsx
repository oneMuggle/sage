import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { listSessionsPage, rename, setPinned, setArchived, deleteSession, setProject, listSessions } =
  vi.hoisted(() => ({
    listSessionsPage: vi.fn(),
    rename: vi.fn(),
    setPinned: vi.fn(),
    setArchived: vi.fn(),
    deleteSession: vi.fn(),
    setProject: vi.fn(),
    listSessions: vi.fn(),
  }));

vi.mock('../../../shared/api', async () => {
  const actual = await vi.importActual<typeof import('../../../shared/api')>('../../../shared/api');
  return {
    ...actual,
    projectApi: {
      ...actual.projectApi,
      listSessionsPage,
    },
  };
});

vi.mock('../../../shared/api/sessionApi', () => ({
  sessionApi: {
    rename,
    setPinned,
    setArchived,
    delete: deleteSession,
    setProject,
    list: listSessions,
  },
}));

import { ConversationsSection } from '../sections/ConversationsSection';
import type { GovernanceData } from '../useGovernanceProject';


const project = {
  id: 'p-1',
  name: 'Sage',
  path: '/w/sage',
  createdAt: 1,
  lastOpenedAt: 2,
  sessionCount: 1,
  lastSessionId: 's1',
};

const governance = {
  project,
  milestones: [],
  profileEntries: [],
  activeProjectType: 'coding',
  bootstrapProgress: { steps: [], done: 0, total: 0 },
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
} as unknown as GovernanceData;

const session = {
  id: 's1',
  title: '周报草稿',
  created_at: 1,
  updated_at: Date.now(),
  last_message_at: null,
  message_count: 2,
  is_pinned: false,
  project_id: 'p-1',
};

function renderSection() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <ConversationsSection
          data={governance}
          onStartSession={vi.fn()}
          onChangeTab={vi.fn()}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('ConversationsSection', () => {
  beforeEach(() => {
    listSessionsPage.mockReset();
    rename.mockReset();
    setPinned.mockReset();
    setArchived.mockReset();
    deleteSession.mockReset();
    setProject.mockReset();
    listSessions.mockReset();
    listSessionsPage.mockResolvedValue({ sessions: [session], total: 1, hasMore: false });
    setProject.mockResolvedValue({ ...session, project_id: null });
  });

  it('renders project conversations and lets the user rename one', async () => {
    rename.mockResolvedValue({ ...session, title: '新标题' });
    renderSection();
    expect(await screen.findByTestId('project-conversation-row')).toBeInTheDocument();
    expect(screen.getByText('周报草稿')).toBeInTheDocument();

    fireEvent.click(screen.getByText('重命名'));
    const input = screen.getByLabelText('会话标题');
    fireEvent.change(input, { target: { value: '新标题' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(rename).toHaveBeenCalledWith('s1', '新标题'));
  });

  it('forwards the search text to the sessions query', async () => {
    renderSection();
    await screen.findByTestId('project-conversation-row');
    fireEvent.change(screen.getByTestId('project-conversations-search'), {
      target: { value: '周报' },
    });
    await waitFor(() =>
      expect(listSessionsPage).toHaveBeenCalledWith(
        'p-1',
        expect.objectContaining({ q: '周报', limit: 20, offset: 0 }),
      ),
    );
  });

  it('archives a conversation through the session API', async () => {
    setArchived.mockResolvedValue({ ...session, is_archived: true });
    renderSection();
    await screen.findByTestId('project-conversation-row');
    fireEvent.click(screen.getByText('归档'));
    await waitFor(() => expect(setArchived).toHaveBeenCalledWith('s1', true));
  });

  it('moves a conversation out of the project', async () => {
    renderSection();
    await screen.findByTestId('project-conversation-row');
    fireEvent.click(screen.getByTestId('project-conversation-move-out'));
    await waitFor(() => expect(setProject).toHaveBeenCalledWith('s1', null));
  });

  it('attaches an existing conversation into the project', async () => {
    const other = {
      ...session,
      id: 's2',
      title: '另一段对话',
      project_id: null,
    };
    listSessions.mockResolvedValue([session, other]);
    setProject.mockResolvedValue({ ...other, project_id: 'p-1' });
    renderSection();
    await screen.findByTestId('project-conversation-row');
    fireEvent.click(screen.getByTestId('project-conversations-attach'));
    const confirm = await screen.findByTestId('attach-conversation-confirm');
    fireEvent.click(confirm);
    await waitFor(() => expect(setProject).toHaveBeenCalledWith('s2', 'p-1'));
  });
});
