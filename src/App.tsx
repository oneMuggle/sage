import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import {
  HashRouter,
  Routes,
  Route,
  Navigate,
  useNavigate,
  useSearchParams,
  useLocation,
} from 'react-router-dom';

import { NavHistoryProvider } from './app/providers/NavHistoryProvider';
import { useTheme } from './app/providers/useTheme';
import { UpdateDialog } from './components/UpdateDialog';
import { loadCurrentSessionId } from './entities/session/storage';
import { onOpenFeedbackRequest } from './features/feedback/feedbackMenu';
import { useSettingsStore } from './features/manage-settings/settingsStore';
import {
  focusOrchThread,
  onGoalNotifyClick,
  onOrchNotifyClick,
} from './features/orch-notify/orchNotify';
import { onSessionNotifyClick } from './features/send-message/sessionNotify';
import { Chat } from './pages/Chat';
import { Welcome } from './pages/Welcome';
import { markBootStageOnce } from './shared/lib/bootStages';
import { OPEN_COMMAND_PALETTE_EVENT } from './shared/lib/commandPaletteEvents';
import { isStartupSessionRestoreSuppressed } from './shared/lib/startupRestoreGuard';
import { useStore } from './shared/lib/store';
import { CommandPalette } from './widgets/command';
import { Layout } from './widgets/layout';
import { ApprovalDialog, RemoteApprovalBridge } from './widgets/permission';
import { InAppPet } from './widgets/pet/InAppPet';
import { PetFocusBridge } from './widgets/pet/PetFocusBridge';
import { TaskCenterPetBridge } from './widgets/pet/TaskCenterPetBridge';
import { QuestionDialog } from './widgets/question';
import { BackendStatusBanner } from './widgets/system/BackendStatusBanner';
import { ShortcutHelpOverlay } from './widgets/system/ShortcutHelpOverlay';

// R24-D6: 路由级代码分割 —— 首屏只加载 Chat/Welcome，低频页面
// (设置/记忆/智能体/技能/Office/知识库/编排/定时任务) 按需加载。
// Electron file:// 下同样减少首屏解析/执行量。
const ProjectsOverview = lazy(() =>
  import('./pages/ProjectsOverview').then((m) => ({ default: m.ProjectsOverview })),
);
const Settings = lazy(() => import('./pages/settings').then((m) => ({ default: m.Settings })));
const Agents = lazy(() => import('./pages/Agents').then((m) => ({ default: m.Agents })));
const Knowledge = lazy(() => import('./pages/Knowledge').then((m) => ({ default: m.Knowledge })));
const Memory = lazy(() => import('./pages/Memory').then((m) => ({ default: m.Memory })));
const Office = lazy(() => import('./pages/Office').then((m) => ({ default: m.Office })));
const Orchestration = lazy(() =>
  import('./pages/Orchestration').then((m) => ({ default: m.Orchestration })),
);
const HiveRooms = lazy(() => import('./pages/HiveRooms').then((m) => ({ default: m.HiveRooms })));
const ScheduledTasks = lazy(() =>
  import('./pages/ScheduledTasks').then((m) => ({ default: m.ScheduledTasks })),
);
const Skills = lazy(() => import('./pages/Skills').then((m) => ({ default: m.default })));
// M1-E (2026-11-03): 专家画廊（独立于智能体页，面向「挑专家去工作」场景）
const Specialists = lazy(() =>
  import('./pages/Specialists').then((m) => ({ default: m.Specialists })),
);
// P2-c (2026-11-07): 专家详情页（/specialists/:id）
const SpecialistDetail = lazy(() =>
  import('./pages/SpecialistDetail').then((m) => ({ default: m.SpecialistDetail })),
);
const Help = lazy(() => import('./pages/Help').then((m) => ({ default: m.Help })));
// Phase 1.9 (2026-10-29): 用户反馈双向会话页
const FeedbackHub = lazy(() =>
  import('./features/feedback/FeedbackHub').then((m) => ({ default: m.FeedbackHub })),
);
// Task 6 (2026-09-15): 模型目录管理页面
const ModelCatalog = lazy(() =>
  import('./pages/ModelCatalog').then((m) => ({ default: m.default })),
);
// 2026-09-19 P5: Arena 控制台（账号池 / 批量注册 / 抽卡 三页签；
// 原 /arena-accounts 页并入 /arena?tab=accounts）
const Arena = lazy(() => import('./pages/Arena').then((m) => ({ default: m.default })));

// Task 12 (2026-09-21): 待办子系统 - 完整管理页
// 与 sidebar TodoSection（预览前 5 条）互补：列出全部待办、新建 / 完成 / 取消 / 删除。
const TodoPage = lazy(() => import('./pages/TodoPage').then((m) => ({ default: m.TodoPage })));
// Scheme 1 (2026-10-18): 项目治理页 — 分层渐进式披露，治理 Tab 从工作台独立路由
const ProjectGovernance = lazy(() =>
  import('./pages/governance/GovernanceShell').then((m) => ({ default: m.GovernanceShell })),
);
// 2026-11-03: 规程分享落地页 — 接收方打开分享链接后预览并导入
const PlaybookSharePage = lazy(() =>
  import('./pages/PlaybookSharePage').then((m) => ({ default: m.PlaybookSharePage })),
);

// 2026-10-17: 闲时自主目标执行系统 — 列表页 + 详情页
const GoalListPage = lazy(() =>
  import('./features/autonomous-goals/GoalListPage').then((m) => ({ default: m.GoalListPage })),
);
const GoalDetailPage = lazy(() =>
  import('./features/autonomous-goals/GoalDetailPage').then((m) => ({ default: m.GoalDetailPage })),
);

// 2026-11-09: 任务中心独立页面（/tasks）
const TasksPage = lazy(() => import('./pages/TasksPage').then((m) => ({ default: m.TasksPage })));

// M4 (2026-11-13): 设计工作台（项目列表 / 创建向导 / 预览迭代导出）
const DesignStudio = lazy(() =>
  import('./pages/DesignStudio').then((m) => ({ default: m.DesignStudio })),
);

// M1 (2026-12-04): 科研工作区 — 9 阶段流水线全生命周期 UI
const ResearchWorkspace = lazy(() =>
  import('./features/research-workspace/ResearchWorkspace').then((m) => ({
    default: m.ResearchWorkspace,
  })),
);

// ChatRoute 内直接调用 hook 形式的 useStore setter 会引入条件调用问题,
// 用 getState() 命令式写入更直白(与 App useEffect 里的用法一致)。
const setCurrentSessionIdFromStore = (id: string) => useStore.getState().setCurrentSessionId(id);

// 批次三 step 6 (spec §4.3 line 150):
// Memory 页"按会话查看摘要"或"来源会话跳转"以 /chat?session=<id> 深链形式进入。
// 该 hook 让 App 在挂载时知道:有深链就别用持久化恢复覆盖当前会话。
// 持久化恢复仍走 loadCurrentSessionId() — 它会延后到 ChatRoute effect
// 之后才落地,但 deep link 一旦设置 session,App 不再盲回写。
function useRequestedSessionId(): string | null {
  const location = useLocation();
  // location.search 在 HashRouter 下为空 query 时为 ''
  if (!location.search) return null;
  const params = new URLSearchParams(location.search);
  const id = params.get('session');
  return id && id.trim() ? id.trim() : null;
}

function AppStartupRestore() {
  const requestedSessionId = useRequestedSessionId();
  const navigate = useNavigate();
  const location = useLocation();
  // 异步恢复期间用户可能已主动导航 —— 解析完成时读最新位置，
  // 避免把用户正在看的页面拽走。
  const locationRef = useRef(location);
  locationRef.current = location;
  useEffect(() => {
    // 深链优先 — 持久化恢复会让位,避免 App 启动异步读到的"上次会话"
    // 覆盖用户明确要打开的目标会话(Memory 页来源跳转 / 摘要视图)。
    if (requestedSessionId) return;
    let cancelled = false;
    loadCurrentSessionId().then((id) => {
      if (cancelled) return;
      if (id) {
        useStore.getState().setCurrentSessionId(id);
        // 冷启动首帧因 currentSessionId 为空会被 ChatRoute 重定向到
        // /welcome；恢复出上次会话后回跳 /chat，避免用户还要手点一次会话。
        // 但恢复可能耗时数秒：用户若已明确新建会话（suppress 标志）或在
        // 欢迎页输入框里打字（focus 在可编辑元素），尊重用户动作不回跳。
        const activeElement =
          typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null;
        const userTyping =
          activeElement !== null &&
          (activeElement.tagName === 'INPUT' ||
            activeElement.tagName === 'TEXTAREA' ||
            activeElement.isContentEditable);
        const { pathname, search } = locationRef.current;
        if (
          (pathname === '/' || pathname === '/welcome') &&
          !search &&
          !userTyping &&
          !isStartupSessionRestoreSuppressed()
        ) {
          navigate('/chat', { replace: true });
        }
      }
    });
    return () => {
      cancelled = true;
    };
  }, [requestedSessionId, navigate]);
  return null;
}

// 2026-08-26: 全局 settings 在 App 启动时加载一次 — 所有 useSettings() 调用
// 共享同一份 state. 之前的 useSettings 在每个组件 mount 时独立 loadSettings,
// Sidebar 永远显示首次 mount 时的 "未配置".
function AppStartupSettings() {
  useEffect(() => {
    void useSettingsStore
      .getState()
      .loadSettings()
      .finally(() => {
        markBootStageOnce('settings_loaded');
      });
  }, []);
  return null;
}

// Phase 7: gate /chat by currentSessionId; fall back to /welcome when missing.
// 批次三 step 6 (spec §4.3 line 150): Memory 页"来源会话跳转"以
// /chat?session=<id> 形式进入 — ChatRoute 消费该参数写入 store,
// 复用 setCurrentSessionId → loadMessages 的既有切换链路。
function ChatRoute() {
  const currentSessionId = useStore((s) => s.currentSessionId);
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedSessionId = searchParams.get('session');
  useEffect(() => {
    if (requestedSessionId && requestedSessionId !== currentSessionId) {
      setCurrentSessionIdFromStore(requestedSessionId);
      // 清掉参数,避免刷新时反复触发会话切换。
      // 注:必须 replace 而非 push,否则后退按钮会停在带 ?session= 的旧 URL。
      setSearchParams({}, { replace: true });
    }
  }, [requestedSessionId, currentSessionId, setSearchParams]);
  if (!currentSessionId) {
    return <Navigate to="/welcome" replace />;
  }
  return <Chat />;
}

// S8 (round4): OS 通知点击 → 聚焦窗口后跳转对应会话。
// 主进程 'sage:event:session-notify-click' 回发 sessionId,这里统一
// 写 currentSessionId + 深链跳转（复用 ChatRoute 的 ?session= 消费链路）。
function SessionNotifyBridge() {
  const navigate = useNavigate();
  useEffect(() => {
    const unlisten = onSessionNotifyClick((sessionId) => {
      useStore.getState().setCurrentSessionId(sessionId);
      navigate(`/chat?session=${encodeURIComponent(sessionId)}`);
    });
    return () => {
      void unlisten?.then((fn) => fn?.());
    };
  }, [navigate]);
  return null;
}

// 2026-11-23 (M4.3a): 编排 run 终态 / 等待审批通知点击 → 深链到任务中心。
// 主进程 'sage:event:orch-notify-click' 回发 {sessionId, runId, taskId}；
// 这里写编排定位请求 + 展开右侧 progress 面板 + 跳到对应会话。
function OrchNotifyBridge() {
  const navigate = useNavigate();
  useEffect(() => {
    const unlisten = onOrchNotifyClick((payload) => {
      if (!focusOrchThread(payload)) return;
      if (!payload.sessionId) return;
      useStore.getState().setCurrentSessionId(payload.sessionId);
      navigate(`/chat?session=${encodeURIComponent(payload.sessionId)}`);
    });
    return () => {
      void unlisten?.then((fn) => fn?.());
    };
  }, [navigate]);
  return null;
}

// 2026-12-28 v56：闲时目标通知点击 → 深链到目标详情页。
// 主进程 'sage:event:goal-notify-click' 回发 {goalId}（待验收/阻塞/完成等终态通知）。
function GoalNotifyBridge() {
  const navigate = useNavigate();
  useEffect(() => {
    const unlisten = onGoalNotifyClick((payload) => {
      if (!payload.goalId) return;
      navigate(`/goals/${encodeURIComponent(payload.goalId)}`);
    });
    return () => {
      void unlisten?.then((fn) => fn?.());
    };
  }, [navigate]);
  return null;
}

// 2026-10-29 (Phase 1.11): 帮助菜单「反馈问题...」→ 主进程回发事件 →
// 跳转 /feedback。与 SessionNotifyBridge 同构。
function FeedbackMenuBridge() {
  const navigate = useNavigate();
  useEffect(() => {
    const unlisten = onOpenFeedbackRequest(() => navigate('/feedback'));
    return () => {
      void unlisten?.then((fn) => fn?.());
    };
  }, [navigate]);
  return null;
}

// 2026-10-30: 桌宠右键「宠物设置…」→ 主进程回发事件 → 跳到设置页 pet tab。
function PetSettingsBridge() {
  const navigate = useNavigate();
  useEffect(() => {
    const unlisten = window.electronAPI?.listen?.('open-settings', () => {
      // Add a nonce so a second click still changes the hash when the user
      // has already switched away from the pet tab.
      navigate(`/settings?tab=pet&t=${Date.now()}`);
    });
    return () => {
      void unlisten?.then((fn) => fn?.());
    };
  }, [navigate]);
  return null;
}

function App() {
  const [commandOpen, setCommandOpen] = useState(false);
  // U18 (round4): 快捷键帮助覆盖层（非输入焦点下按 ? 打开）
  const [shortcutHelpOpen, setShortcutHelpOpen] = useState(false);

  // 闲时活动上报：启动时初始化，节流上报用户活动到后端 IdleDetector
  useEffect(() => {
    import('./entities/autonomous-goals/idleReporter').then(({ initIdleReporter }) => {
      initIdleReporter();
    });
  }, []);

  // R40: Ctrl+N 新建会话 —— 全局快捷键（仅无 modifier 冲突时触发）
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'n') {
        e.preventDefault();
        useStore
          .getState()
          .createSession()
          .then((id) => {
            useStore.getState().setCurrentSessionId(id);
            window.location.hash = '#/chat';
          })
          .catch(() => {});
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  // R47: Ctrl+Shift+D 切换暗色/亮色主题。
  // 2026-09 修复: 旧实现手写 DOM/localStorage —— 只切 .dark 不设 data-theme
  // (暗色变量组不生效)、存储 key 写成 sage:theme-mode 而读取方是 sage-theme
  // (重启后主题回滚)、且绕过 ThemeProvider 使其内部 resolved 变陈旧
  // (之后用设置页/命令面板切主题方向反转)。改走 useTheme().setMode 单一来源。
  const { resolved, setMode } = useTheme();
  const themeToggleRef = useRef({ resolved });
  themeToggleRef.current = { resolved };
  useEffect(() => {
    const onThemeToggle = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key === 'D') {
        e.preventDefault();
        setMode(themeToggleRef.current.resolved === 'dark' ? 'light' : 'dark');
      }
    };
    window.addEventListener('keydown', onThemeToggle);
    return () => window.removeEventListener('keydown', onThemeToggle);
  }, [setMode]);

  return (
    <HashRouter>
      <NavHistoryProvider>
        <AppKeyboardBridge
          setCommandOpen={setCommandOpen}
          setShortcutHelpOpen={setShortcutHelpOpen}
        />
        <BackendStatusBanner />
        <AppStartupRestore />
        <AppStartupSettings />
        <SessionNotifyBridge />
        <OrchNotifyBridge />
        <GoalNotifyBridge />
        <FeedbackMenuBridge />
        <PetSettingsBridge />
        <PetFocusBridge />
        <Routes>
          {/* 2026-11-03: 规程分享落地页 — 接收方无需先进入工作台即可预览/导入 */}
          <Route
            path="/share/playbook/:token"
            element={
              <Suspense fallback={<div className="flex-1" />}>
                <PlaybookSharePage />
              </Suspense>
            }
          />
          <Route
            path="/"
            element={
              <Suspense fallback={<div className="flex-1" />}>
                <Layout />
              </Suspense>
            }
          >
            <Route index element={<Navigate to="/chat" replace />} />
            <Route path="welcome" element={<Welcome />} />
            <Route path="chat" element={<ChatRoute />} />
            <Route path="settings" element={<Settings />} />
            <Route path="memory" element={<Memory />} />
            <Route path="agents" element={<Agents />} />
            <Route path="specialists" element={<Specialists />} />
            <Route path="specialists/:id" element={<SpecialistDetail />} />
            <Route path="skills" element={<Skills />} />
            <Route path="office" element={<Office />} />
            {/* M4 (2026-11-13): 设计工作台 */}
            <Route path="design" element={<DesignStudio />} />
            {/* M1 (2026-12-04): 科研工作区 — 9 阶段流水线 */}
            <Route path="research" element={<ResearchWorkspace />} />
            <Route path="projects/governance/:projectId" element={<ProjectGovernance />} />
            <Route path="projects" element={<ProjectsOverview />} />
            <Route path="knowledge" element={<Knowledge />} />
            <Route path="scheduled" element={<ScheduledTasks />} />
            <Route path="orchestration" element={<Orchestration />} />
            {/* Agent Hive P1：群协作（rooms） */}
            <Route path="hive" element={<HiveRooms />} />
            <Route path="help" element={<Help />} />
            {/* 2026-10-29: 用户反馈双向会话页（帮助菜单"反馈问题..."入口） */}
            <Route path="feedback" element={<FeedbackHub />} />
            {/* Task 6 (2026-09-15): 模型目录管理 */}
            <Route path="model-catalog" element={<ModelCatalog />} />
            {/* 2026-09-19: Arena 账号池 + 注册辅助 + 模型观测（P5 起并入 /arena） */}
            <Route path="arena-accounts" element={<Navigate to="/arena" replace />} />
            {/* 2026-09-19 P5: Arena 控制台三页签 */}
            <Route path="arena" element={<Arena />} />
            {/* Task 12 (2026-09-21): 待办完整管理页（侧边栏 Plus 按钮跳转入口） */}
            <Route path="todos" element={<TodoPage />} />
            {/* 2026-11-09: 任务中心独立页面 */}
            <Route path="tasks" element={<TasksPage />} />
            {/* 2026-10-17: 闲时自主目标执行系统 */}
            <Route path="goals" element={<GoalListPage />} />
            <Route path="goals/:goalId" element={<GoalDetailPage />} />
          </Route>
        </Routes>
        <CommandPalette open={commandOpen} onOpenChange={setCommandOpen} />
        {/* U18: 快捷键帮助覆盖层（? 触发，Esc/点背景关闭） */}
        <ShortcutHelpOverlay open={shortcutHelpOpen} onClose={() => setShortcutHelpOpen(false)} />
        {/* M1: 全局工具审批模态框 — 由 permission_request 流事件驱动 */}
        <ApprovalDialog />
        <RemoteApprovalBridge />
        {/* M2 part B: 全局提问模态框 — 由 ask_user_question 流事件驱动 */}
        <QuestionDialog />
        {/* Task 11: 全局更新对话框 — 由 update:state-changed 事件驱动 */}
        <UpdateDialog />
        {/* 2026-10-31: displayMode=in-app/both 时的应用内角落宠物 */}
        <InAppPet />
        {/* 2026-10-31: Task Center 后台任务上报给宠物 */}
        <TaskCenterPetBridge />
      </NavHistoryProvider>
    </HashRouter>
  );
}

/**
 * 全局快捷键监听：Ctrl/Cmd+K 打开命令面板，F1 跳转帮助中心，? 打开快捷键帮助。
 * 必须在 Router 内部渲染（依赖 useNavigate）。
 */
function AppKeyboardBridge({
  setCommandOpen,
  setShortcutHelpOpen,
}: {
  setCommandOpen: (v: boolean | ((p: boolean) => boolean)) => void;
  setShortcutHelpOpen: (v: boolean | ((p: boolean) => boolean)) => void;
}) {
  const navigate = useNavigate();
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault();
        setCommandOpen((prev) => !prev);
        return;
      }
      // F1: 打开帮助中心
      if (e.key === 'F1') {
        e.preventDefault();
        navigate('/help');
        return;
      }
      // U18: '?' = Shift+/，输入焦点内不劫持（用户可能真的想输入问号）
      if (e.key === '?' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const target = e.target as HTMLElement | null;
        const tag = target?.tagName;
        const isTextInput =
          tag === 'INPUT' ||
          tag === 'TEXTAREA' ||
          tag === 'SELECT' ||
          target?.isContentEditable === true;
        if (!isTextInput) {
          e.preventDefault();
          setShortcutHelpOpen((prev) => !prev);
        }
      }
    };
    window.addEventListener('keydown', handler);
    // UX-IA R1 A1：侧栏「搜索」按钮等非键盘入口请求打开命令面板
    const openPalette = () => setCommandOpen(true);
    window.addEventListener(OPEN_COMMAND_PALETTE_EVENT, openPalette);
    return () => {
      window.removeEventListener('keydown', handler);
      window.removeEventListener(OPEN_COMMAND_PALETTE_EVENT, openPalette);
    };
  }, [navigate, setCommandOpen, setShortcutHelpOpen]);
  return null;
}

export default App;
