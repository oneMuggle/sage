/**
 * Tool renderer registry — maps tool names to specialized renderer components.
 *
 * Usage in Message.tsx:
 *   const Renderer = resolveToolRenderer(tc.name);
 *   return <Renderer tc={tc} />;
 *
 * Unknown tool names return null — caller falls back to the generic card.
 */

import type { ComponentType } from 'react';

import type { ToolCall } from '../../../shared/lib/store';

import { BashToolRenderer } from './BashToolRenderer';
import { FileWriteToolRenderer } from './FileWriteToolRenderer';
import { WebSearchToolRenderer } from './WebSearchToolRenderer';
import { getToolVariant, type ToolVariant } from './variants';

export type ToolRendererProps = { tc: ToolCall };
export type ToolRenderer = ComponentType<ToolRendererProps>;

/** 工具名 → 专用渲染器映射表 */
const REGISTRY: Readonly<Record<string, ToolRenderer>> = {
  // Shell / terminal
  bash: BashToolRenderer,
  terminal: BashToolRenderer,
  run_shell: BashToolRenderer,

  // File write / edit
  write_file: FileWriteToolRenderer,
  edit_file: FileWriteToolRenderer,

  // Web search
  web_search: WebSearchToolRenderer,
  search_web: WebSearchToolRenderer,
};

/**
 * 查找工具名对应的专用渲染器。
 * 未注册 → 返回 null，调用方应降级到通用卡片。
 */
export function resolveToolRenderer(toolName: string): ToolRenderer | null {
  return REGISTRY[toolName] ?? null;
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
