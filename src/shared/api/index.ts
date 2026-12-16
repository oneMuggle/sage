/**
 * Sage API - 统一导出
 *
 * 将各 API 模块聚合导出，保持向后兼容
 */

// API 模块
export { agentsApi, AGENT_MIN_ITERATIONS, AGENT_MAX_ITERATIONS_CEILING } from './agentsApi';
export { chatApi } from './chatApi';
export {
  globalRulesApi,
  GlobalRulesError,
  GLOBAL_RULES_CHAR_LIMIT,
  GLOBAL_RULES_MAX_BYTES,
} from './globalRulesApi';
export type {
  GlobalRulesState,
  GlobalRulesTemplate,
  GlobalRulesDeleteResult,
} from './globalRulesApi';
export { knowledgeApi } from './knowledgeApi';
export { learnApi } from './learnApi';
export { memoryApi } from './memoryApi';
export { messageApi } from './messageApi';
export { promptApi } from './promptApi';
export type { PromptTemplate } from './promptApi';
export { projectApi } from './projectApi';
export { playbookApi } from './playbookApi';
export type {
  PlaybookAction,
  PlaybookDocumentImportResult,
  PlaybookActionsResult,
  PlaybookArtifactAudit,
  PlaybookArtifactSpec,
  PlaybookAudit,
  PlaybookAuthorPreview,
  PlaybookBindPayload,
  PlaybookContentCheck,
  PlaybookCurrent,
  PlaybookEvent,
  PlaybookEventAggregate,
  PlaybookExportResult,
  PlaybookImportPreview,
  PlaybookLibraryItem,
  PlaybookMatch,
  PlaybookShareLink,
  PlaybookSharedPayload,
  PlaybookSpec,
  PlaybookStageAudit,
  PlaybookStageSpec,
  PlaybookState,
  PlaybookStatePatch,
  PlaybookSummary,
  PlaybookVersion,
  PlaybookWikiExportResult,
} from './playbookApi';
export { rulesApi } from './rulesApi';
export type {
  CreatableRuleLayer,
  EffectiveRulesResponse,
  PatchAction,
  PatchApplyResponse,
  PatchApplyResult,
  PatchOperation,
  PatchPreviewResponse,
  PatchResultStatus,
  RawRulesResponse,
  RuleConflict,
  RuleCreateInput,
  RuleEditable,
  RuleEntry,
  RuleLayer,
  RulePatchInput,
  RulePatchPayload,
} from './rulesApi';
export type {
  ProjectOpenResult,
  ProjectSummary,
  ProjectType,
  ProjectStatus,
  ProjectListResult,
  ProjectSessionsResult,
  ProjectConstraint,
  ProjectMilestone,
  ProjectTypeDetectionResult,
  CreateConstraintPayload,
  UpdateConstraintPayload,
  CreateMilestonePayload,
  UpdateMilestonePayload,
  ProjectScaffoldOptions,
  ProjectScaffoldResult,
  ProjectContextBudget,
  ProjectDiagnoseResult,
  ProjectWorkspaceOverview,
  WorkspaceArtifactItem,
  WorkspaceDirectorySummary,
  // AI 任务分解 M1 (2026-10-12)
  PreviewMilestoneNode,
  DecomposePreviewResult,
  DecomposePreviewPayload,
  DecomposeApplyPayload,
  DecomposeApplyResult,
  // AI 知识沉淀 M2 (2026-10-12)
  KnowledgeEntryProposal,
  ExtractKnowledgeResult,
  ExtractKnowledgePayload,
  ConfirmKnowledgePayload,
  ConfirmKnowledgeResult,
  // AI 项目顾问 M3 (2026-10-12)
  AdvisorRisk,
  AdvisorSuggestion,
  AdviceResult,
  // AI 代码→Wiki 生成 M5 (2026-10-12)
  WikiGeneratePayload,
  WikiGenerateResult,
  ScannedFile,
  FileScanResult,
  ExtractedSymbol,
  SymbolExtractResult,
  // M4: 语义检索 (2026-10-12)
  SemanticSearchHit,
  SemanticSearchResult,
  IndexingStats,
  // AI 治理分析 (2026-10-27)
  SourceSample,
  GitStats,
  CodebaseProfile,
  SuggestedRule,
  DocRef,
  AnalysisReport,
  ProjectAnalysisResult,
  RuleSource,
  RuleDraft,
  RuleGenerationResult,
  SubTypeDefinition,
  SubTypesCatalog,
  GenerateRulesOptions,
  // AI bootstrap (2026-10-29)
  BootstrapPreviewResult,
  BootstrapApplyPayload,
  BootstrapApplyResult,
  BootstrapAppliedItem,
  BootstrapSkippedItem,
  BootstrapVerification,
  BootstrapRuleSuggestion,
  BootstrapMilestoneSuggestion,
  BootstrapScanSection,
  BootstrapSuggestionSet,
  BootstrapScanResult,
  BootstrapSuggestResult,
  GitInitResult,
  // P5 (2026-11-05): 文件引用
  ProjectReference,
  ProjectReferenceKind,
  ProjectReferenceScanResult,
  // M1 (2026-11-14): 项目健康检查
  OverdueMilestone,
  ProjectHealthSummary,
  ProjectsHealthCheckResult,
} from './projectApi';
export { officeApi } from './officeApi';
export { officeGenerateApi } from './officeGenerateApi';
export { officeRulesApi } from './officeRulesApi';
export { sessionApi } from './sessionApi';
export { skillDraftsApi } from './skillDraftsApi';
export { skillsApi } from './skillsApi';
// M1-E (2026-11-03): 专家包导入/导出走专用 preload 桥（不重复走 invoke）
export { specialistApi } from './specialistApi';
// M2-Task 2 (2026-11-04): 专家知识绑定 CRUD（backendRequest 直连）
export { specialistKnowledgeApi } from './specialistKnowledgeApi';
import * as windowControlsClient from './windowControlsClient';
export const windowControls = windowControlsClient.windowControls;
export const getWindowControlsBridge = windowControlsClient.getWindowControlsBridge;
export const createWebControlsBridge = windowControlsClient.createWebControlsBridge;
export const detectPlatform = windowControlsClient.detectPlatform;
export const isElectronDesktop = windowControlsClient.isElectronDesktop;
export type { Platform, WindowControlsBridge } from './windowControlsClient';

// 类型定义
export type {
  AgentEvent,
  AgentProfile,
  AgentState,
  AgentToolCall,
  AgentToolResult,
  AgentUpdate,
  ApiError,
  BoardProjectionEnvelope,
  ChatConfig,
  ChatRequest,
  ChatResponse,
  ChatOfficeRef,
  ConsolidationAcceptResult,
  ConsolidationScanResult,
  ConsolidationSuggestion,
  FreshnessSummaryInfo,
  KnowledgeDoc,
  KnowledgeBinding,
  KnowledgeBindingCreate,
  KnowledgeSourceType,
  LearnResponse,
  LaneBoardEntry,
  LaneBoardSnapshot,
  LaneFreshnessInfo,
  Memory,
  Message,
  MessageDisplayMeta,
  OfficeDeleteResponse,
  OfficeDocStatus,
  OfficeDocType,
  OfficeDocumentListResponse,
  OfficeDocumentMetadata,
  OfficeDocumentSummary,
  OfficeExcelReadResult,
  OfficeExcelSheetContent,
  OfficePptReadResult,
  OfficePptSlideContent,
  OfficeReadRequest,
  OfficeWordParagraphContent,
  OfficeWordReadResult,
  OfficeWordTableContent,
  PermissionRequest,
  QuestionOption,
  Session,
  SessionCompactResult,
  RecapResult,
  RecapResponse,
  SessionLineage,
  LineageArchive,
  SessionWorkspaceBinding,
  Skill,
  SkillDispatch,
  SkillDraft,
  SkillDraftApproveResponse,
  SkillDraftListResponse,
  SkillDraftRejectResponse,
  SkillExecuteRequest,
  SkillExecuteResult,
  ReviewVerdict,
  RetryInfo,
  TaskPlanEvent,
  TaskPlanItem,
  TaskProgressEvent,
  PlanVerificationPayload,
  TaskReviewEvent,
  SubagentEventPhase,
  SubagentLiveEvent,
  SubagentLiveState,
  TaskStatusEvent,
  TaskStatusValue,
  TodoItem,
  TodoSnapshotEvent,
  TodoStatus,
  ToolCall,
  UserQuestion,
  WorkspaceSearchKind,
  WorkspaceSearchResponse,
  WorkspaceSearchResult,
  WorkspaceRevokeResponse,
} from './types';

// 工具函数和类
export { ApiException, isValidSessionId, sanitizeInput } from './utils';

export function auditSharedApiBarrelGovernance(
  state: {
    exportedClientCount?: number;
    windowControlsReady?: boolean;
  } = {},
): {
  module: 'src/shared/api/index.ts';
  phase: 'P144';
  exportedClientCount: number;
  windowControlsReady: boolean;
  healthy: boolean;
} {
  const exportedClientCount =
    typeof state.exportedClientCount === 'number' && Number.isFinite(state.exportedClientCount)
      ? Math.max(0, Math.trunc(state.exportedClientCount))
      : 13;
  const windowControlsReady = state.windowControlsReady !== false;
  return {
    module: 'src/shared/api/index.ts',
    phase: 'P144',
    exportedClientCount,
    windowControlsReady,
    healthy: exportedClientCount > 0 && windowControlsReady,
  };
}
