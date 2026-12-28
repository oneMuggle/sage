/**
 * Tool renderer registry — maps tool names to specialized renderer components.
 *
 * Usage in Message.tsx:
 *   const Renderer = resolveToolRenderer(tc.name);
 *   return <Renderer tc={tc} />;
 *
 * Unknown tool names return null — caller falls back to the generic card.
 * P2-P: 运行时可注册/注销（插件 / MCP 扩展入口）；内置映射在模块初始化写入。
 */

import type { ComponentType } from 'react';

import type { ToolCall } from '../../../shared/lib/store';

import { AskQuestionRenderer } from './AskQuestionRenderer';
import { BashToolRenderer } from './BashToolRenderer';
import { FetchToolRenderer } from './FetchToolRenderer';
import { FileReadToolRenderer } from './FileReadToolRenderer';
import { FileWriteToolRenderer } from './FileWriteToolRenderer';
import { GoalProposalRenderer } from './GoalProposalRenderer';
import { SearchToolRenderer } from './SearchToolRenderer';
import { WebSearchToolRenderer } from './WebSearchToolRenderer';
import { getToolVariant, type ToolVariant } from './variants';

export type ToolRendererProps = { tc: ToolCall };
export type ToolRenderer = ComponentType<ToolRendererProps>;

/** 工具名 → 专用渲染器映射表（内置 + 运行时注册） */
const REGISTRY = new Map<string, ToolRenderer>([
  // Shell / terminal
  ['bash', BashToolRenderer],
  ['terminal', BashToolRenderer],
  ['run_shell', BashToolRenderer],

  // File write / edit
  ['write_file', FileWriteToolRenderer],
  ['edit_file', FileWriteToolRenderer],

  // Web search
  ['web_search', WebSearchToolRenderer],
  ['search_web', WebSearchToolRenderer],

  // P2-P：内置渲染器扩展 —— 文件读取 / 工作区检索 / 抓取下载
  ['read_file', FileReadToolRenderer],
  ['list_dir', FileReadToolRenderer],
  ['grep_search', SearchToolRenderer],
  ['glob_search', SearchToolRenderer],
  ['symbol_search', SearchToolRenderer],
  ['web_fetch', FetchToolRenderer],
  ['http_download', FetchToolRenderer],

  // 2026-12-26：问答留痕 —— ask_user_question 专用卡（verdict + 只读问答记录）
  ['ask_user_question', AskQuestionRenderer],

  // v56 goal-lifecycle：目标立项提案卡（确认立项 / 忽略）
  ['goal_draft', GoalProposalRenderer],
]);

function normalizeToolNames(names: string | string[]): string[] {
  const rawList = Array.isArray(names) ? names : [names];
  const seen = new Set<string>();
  const normalized: string[] = [];
  for (const raw of rawList) {
    const name = String(raw ?? '').trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    normalized.push(name);
  }
  return normalized;
}

/**
 * 运行时注册专用渲染器（插件 / MCP 扩展入口）。
 * 支持单个或多个工具名；同名后注册覆盖先前映射；空白名忽略。
 */
export function registerToolRenderer(names: string | string[], renderer: ToolRenderer): void {
  for (const name of normalizeToolNames(names)) {
    REGISTRY.set(name, renderer);
  }
}

/** 运行时注销专用渲染器（未知名称静默忽略）。 */
export function unregisterToolRenderer(names: string | string[]): void {
  for (const name of normalizeToolNames(names)) {
    REGISTRY.delete(name);
  }
}

/** 列出当前已注册的工具名（排序；审计 / 调试用）。 */
export function listRegisteredToolRenderers(): string[] {
  return Array.from(REGISTRY.keys()).sort();
}

/**
 * 查找工具名对应的专用渲染器。
 * 未注册 → 返回 null，调用方应降级到通用卡片。
 */
export function resolveToolRenderer(toolName: string): ToolRenderer | null {
  return REGISTRY.get(toolName) ?? null;
}

/**
 * 获取工具名对应的视觉变体。
 * 用于通用卡片显示工具类型图标和颜色。
 */
export function resolveToolVariant(toolName: string): ToolVariant {
  return getToolVariant(toolName);
}

export interface ToolRendererRegistryAuditInput {
  registeredToolNames: string[];
  hasDefaultRenderer: boolean;
  duplicateRegistrations: number;
}

export interface ToolRendererRegistryAuditReport {
  uniqueToolCount: number;
  hasDefaultRenderer: boolean;
  healthy: boolean;
  issueCodes: string[];
}

export function evaluateToolRendererRegistryGovernanceAudit(
  input: ToolRendererRegistryAuditInput,
): ToolRendererRegistryAuditReport {
  const issueCodes: string[] = [];
  const normalized = input.registeredToolNames
    .map((name) => name.trim())
    .filter((name) => name.length > 0);
  const uniqueToolCount = new Set(normalized).size;
  if (uniqueToolCount === 0) {
    issueCodes.push('TOOL_RENDERER_REGISTRY_EMPTY');
  }
  if (!input.hasDefaultRenderer) {
    issueCodes.push('TOOL_RENDERER_DEFAULT_MISSING');
  }
  if (input.duplicateRegistrations > 0 || uniqueToolCount !== normalized.length) {
    issueCodes.push('TOOL_RENDERER_DUPLICATE_REGISTRATION');
  }
  return {
    uniqueToolCount,
    hasDefaultRenderer: input.hasDefaultRenderer,
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}
