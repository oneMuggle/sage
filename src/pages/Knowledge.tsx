// Knowledge Page - Wiki workspace with multi-panel layout
import { useEffect } from 'react';

import { useResearchStore } from '../entities/wiki/research-store';
import { useWikiStore } from '../entities/wiki/store';
import { useI18n, type TranslationKey } from '../shared/lib/i18n';
import {
  IconSidebar,
  LeftPanel,
  RightPanel,
  SourcesView,
  WikiChat,
  WikiEditor,
  WikiGraphView,
  WikiInsightsPanel,
  WikiLintView,
  WikiProjectPicker,
  WikiQueuePanel,
  WikiReviewView,
  WikiSearch,
} from '../widgets/wiki';

const VIEW_TITLE_KEYS: Record<string, TranslationKey> = {
  browser: 'knowledge.view.browser',
  search: 'knowledge.view.search',
  chat: 'knowledge.view.chat',
  graph: 'knowledge.view.graph',
  insights: 'knowledge.view.insights',
  lint: 'knowledge.view.lint',
  review: 'knowledge.view.review',
  sources: 'knowledge.view.sources',
  queue: 'knowledge.view.queue',
};

export function Knowledge() {
  const { t } = useI18n();
  // selector 订阅 (F4): 只在关心的字段变化时重渲染。此前的 useState 镜像 +
  // 无 selector 的 store.subscribe 让 store 任何字段变化都整页重渲染,
  // 与旁边注释宣称的"带 selector"相反。
  const activeView = useWikiStore((s) => s.activeView);
  const project = useWikiStore((s) => s.project);
  const graphData = useWikiStore((s) => s.graphData);
  const researchPanelOpen = useResearchStore((s) => s.panelOpen);
  const loadGraph = useWikiStore.getState().loadGraph;
  const openFile = useWikiStore.getState().openFile;

  // 切到 graph 视图时加载图谱
  useEffect(() => {
    if (activeView === 'graph' && project && !graphData) {
      void loadGraph();
    }
  }, [activeView, project, graphData, loadGraph]);

  if (!project) {
    return (
      <div className="flex flex-1 overflow-hidden">
        <IconSidebar />
        <div className="flex-1 flex flex-col overflow-hidden">
          <div className="h-12 flex items-center px-5 border-b border-border bg-surface flex-shrink-0">
            <h2 className="text-ui-xl font-semibold text-text">{t('knowledge.title')}</h2>
          </div>
          <div className="flex-1 overflow-hidden">
            <WikiProjectPicker />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-1 overflow-hidden">
      {/* Icon Sidebar - 左侧图标导航栏 */}
      <IconSidebar />

      {/* Left Panel - 左侧面板（仅 browser/search 视图显示） */}
      {(activeView === 'browser' || activeView === 'search') && (
        <div className="w-56 border-r border-border bg-surface flex-shrink-0 flex flex-col overflow-hidden">
          <LeftPanel />
        </div>
      )}

      {/* Main Content Area */}
      <div className="flex-1 min-w-0 overflow-hidden flex flex-col">
        {/* 顶部标题栏 */}
        <div
          data-testid="view-title"
          data-view={activeView}
          className="h-12 flex items-center px-5 border-b border-border bg-surface flex-shrink-0"
        >
          <h2 className="text-ui-xl font-semibold text-text">
            {t('knowledge.title')} ·{' '}
            {VIEW_TITLE_KEYS[activeView] ? t(VIEW_TITLE_KEYS[activeView]) : activeView}
          </h2>
          <span className="ml-auto text-xs text-muted">
            {t('knowledge.current_view')}{' '}
            <code className="px-1 py-0.5 rounded bg-bg-muted text-primary">{activeView}</code>
          </span>
        </div>
        {/* 内容区 */}
        <div className="flex-1 min-h-0 overflow-hidden">
          {renderMainView(activeView, {
            openFile,
            graphData,
            project,
          })}
        </div>
      </div>

      {/* Right Panel - 预览（browser 视图）或研究面板（任意视图打开时） */}
      {(activeView === 'browser' || researchPanelOpen) && <RightPanel />}
    </div>
  );
}

interface MainViewProps {
  openFile: (path: string) => Promise<void>;
  graphData: ReturnType<typeof useWikiStore.getState>['graphData'];
  project: ReturnType<typeof useWikiStore.getState>['project'];
}

function renderMainView(activeView: string, props: MainViewProps) {
  const handleOpenFile = (path: string) => {
    void props.openFile(path);
    useWikiStore.setState({ activeView: 'browser' });
  };

  switch (activeView) {
    case 'browser':
      return <WikiEditor />;
    case 'search':
      return <WikiSearch />;
    case 'chat':
      return <WikiChat />;
    case 'graph':
      return props.graphData ? (
        <WikiGraphView data={props.graphData} query="" onNodeClick={handleOpenFile} />
      ) : (
        <div className="flex h-full items-center justify-center text-muted text-sm">
          加载图谱中...
        </div>
      );
    case 'insights':
      return props.project ? (
        <WikiInsightsPanel projectPath={props.project.path} onNodeClick={handleOpenFile} />
      ) : (
        <div className="flex h-full items-center justify-center text-muted text-sm">
          请先选择项目
        </div>
      );
    case 'lint':
      return props.project ? (
        <WikiLintView projectPath={props.project.path} />
      ) : (
        <div className="flex h-full items-center justify-center text-muted text-sm">
          请先选择项目
        </div>
      );
    case 'review':
      return props.project ? (
        <WikiReviewView projectPath={props.project.path} />
      ) : (
        <div className="flex h-full items-center justify-center text-muted text-sm">
          请先选择项目
        </div>
      );
    case 'sources':
      return <SourcesView />;
    case 'queue':
      return props.project ? (
        <WikiQueuePanel projectPath={props.project.path} />
      ) : (
        <div className="flex h-full items-center justify-center text-muted text-sm">
          请先选择项目
        </div>
      );
    default:
      return <WikiEditor />;
  }
}

export interface KnowledgePageAuditInput {
  activeProjectId: string;
  activeViewMode: string;
  allowedViewModes: string[];
  isWikiReady: boolean;
}

export interface KnowledgePageAuditReport {
  normalizedProjectId: string;
  viewModeSupported: boolean;
  healthy: boolean;
  issueCodes: string[];
}

// eslint-disable-next-line react-refresh/only-export-components
export function evaluateKnowledgePageGovernanceAudit(
  input: KnowledgePageAuditInput,
): KnowledgePageAuditReport {
  const issueCodes: string[] = [];
  const normalizedProjectId = input.activeProjectId.trim();
  if (!normalizedProjectId) {
    issueCodes.push('KNOWLEDGE_PAGE_PROJECT_ID_EMPTY');
  }
  const normalizedModes = input.allowedViewModes.map((m) => m.trim());
  const viewModeSupported = normalizedModes.includes(input.activeViewMode.trim());
  if (!viewModeSupported) {
    issueCodes.push('KNOWLEDGE_PAGE_VIEW_MODE_UNSUPPORTED');
  }
  if (!input.isWikiReady) {
    issueCodes.push('KNOWLEDGE_PAGE_WIKI_NOT_READY');
  }
  return {
    normalizedProjectId,
    viewModeSupported,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}
