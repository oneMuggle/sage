/**
 * Tool variant system — classifies tools into visual categories.
 *
 * Each variant has:
 * - Icon: Lucide icon representing the tool type
 * - Color: Tailwind color class for visual distinction
 * - Summary function: Generates concise text from tool arguments
 */

import type { LucideProps } from 'lucide-react';
import { Search, Eye, FileEdit, GitCompare, Code2, Globe, Brain, Wrench } from 'lucide-react';
import type { ComponentType } from 'react';

export type ToolVariant =
  | 'search'
  | 'read'
  | 'write'
  | 'edit'
  | 'code'
  | 'network'
  | 'memory'
  | 'default';

export interface ToolVariantConfig {
  icon: ComponentType<LucideProps>;
  color: string;
  bgColor: string;
  borderColor: string;
  label: string;
  summarize: (args: Record<string, unknown>) => string;
}

const truncate = (text: string, maxLen = 40): string => {
  if (text.length <= maxLen) return text;
  return text.slice(0, maxLen - 1) + '…';
};

const safeString = (value: unknown): string => {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (value === null || value === undefined) return '';
  return JSON.stringify(value);
};

export const VARIANT_CONFIGS: Record<ToolVariant, ToolVariantConfig> = {
  search: {
    icon: Search,
    color: 'text-blue-500',
    bgColor: 'bg-blue-500/10',
    borderColor: 'border-blue-500/20',
    label: '搜索',
    summarize: (args) => {
      const query = safeString(args.query ?? args.pattern ?? args.term ?? '');
      return query ? truncate(query, 30) : '搜索';
    },
  },

  read: {
    icon: Eye,
    color: 'text-gray-500',
    bgColor: 'bg-gray-500/10',
    borderColor: 'border-gray-500/20',
    label: '读取',
    summarize: (args) => {
      const path = safeString(args.path ?? args.file ?? args.filename ?? '');
      if (path) {
        const parts = path.split('/');
        return truncate(parts[parts.length - 1] || path, 25);
      }
      return '读取';
    },
  },

  write: {
    icon: FileEdit,
    color: 'text-green-500',
    bgColor: 'bg-green-500/10',
    borderColor: 'border-green-500/20',
    label: '写入',
    summarize: (args) => {
      const path = safeString(args.path ?? args.file ?? args.filename ?? '');
      if (path) {
        const parts = path.split('/');
        return truncate(parts[parts.length - 1] || path, 25);
      }
      return '写入';
    },
  },

  edit: {
    icon: GitCompare,
    color: 'text-amber-500',
    bgColor: 'bg-amber-500/10',
    borderColor: 'border-amber-500/20',
    label: '编辑',
    summarize: (args) => {
      const path = safeString(args.path ?? args.file ?? args.filename ?? '');
      if (path) {
        const parts = path.split('/');
        return truncate(parts[parts.length - 1] || path, 25);
      }
      return '编辑';
    },
  },

  code: {
    icon: Code2,
    color: 'text-purple-500',
    bgColor: 'bg-purple-500/10',
    borderColor: 'border-purple-500/20',
    label: '执行',
    summarize: (args) => {
      const cmd = safeString(args.command ?? args.cmd ?? args.code ?? '');
      return cmd ? truncate(cmd.split('\n')[0], 30) : '执行';
    },
  },

  network: {
    icon: Globe,
    color: 'text-cyan-500',
    bgColor: 'bg-cyan-500/10',
    borderColor: 'border-cyan-500/20',
    label: '网络',
    summarize: (args) => {
      const url = safeString(args.url ?? args.endpoint ?? '');
      if (url) {
        try {
          const parsed = new URL(url);
          return truncate(parsed.hostname + parsed.pathname, 30);
        } catch {
          return truncate(url, 30);
        }
      }
      return '网络请求';
    },
  },

  memory: {
    icon: Brain,
    color: 'text-orange-500',
    bgColor: 'bg-orange-500/10',
    borderColor: 'border-orange-500/20',
    label: '记忆',
    summarize: (args) => {
      const action = safeString(args.action ?? args.operation ?? '');
      const key = safeString(args.key ?? args.query ?? args.id ?? '');
      if (action && key) return `${action}: ${truncate(key, 20)}`;
      if (key) return truncate(key, 25);
      return '记忆操作';
    },
  },

  default: {
    icon: Wrench,
    color: 'text-text-muted',
    bgColor: 'bg-bg-subtle',
    borderColor: 'border-border',
    label: '工具',
    summarize: (args) => {
      const keys = Object.keys(args);
      if (keys.length === 0) return '';
      const firstKey = keys[0];
      const firstVal = safeString(args[firstKey]);
      return firstVal ? truncate(`${firstKey}: ${firstVal}`, 30) : firstKey;
    },
  },
};

/**
 * Maps tool names to their visual variant.
 * Tools not in this map use the 'default' variant.
 */
const TOOL_VARIANT_MAP: Readonly<Record<string, ToolVariant>> = {
  search: 'search',
  web_search: 'search',
  search_web: 'search',
  codebase_search: 'search',
  grep_search: 'search',
  symbol_search: 'search',
  file_summary: 'search',

  read: 'read',
  read_file: 'read',
  list_dir: 'read',
  glob_search: 'read',

  write: 'write',
  write_file: 'write',

  edit: 'edit',
  edit_file: 'edit',
  apply_patch: 'edit',

  code: 'code',
  bash: 'code',
  terminal: 'code',
  run_shell: 'code',
  execute_code: 'code',

  network: 'network',
  web_fetch: 'network',
  http_download: 'network',
  download_status: 'network',
  download_cancel: 'network',

  memory: 'memory',
  memory_search: 'memory',
  memory_save: 'memory',
  memory_list: 'memory',
  session_search: 'memory',
  session_read: 'memory',
};

export function getToolVariant(toolName: string): ToolVariant {
  return TOOL_VARIANT_MAP[toolName] ?? 'default';
}

export function getToolVariantConfig(toolName: string): ToolVariantConfig {
  const variant = getToolVariant(toolName);
  return VARIANT_CONFIGS[variant];
}

export interface ToolVariantAuditInput {
  toolName: string;
  hasArgs: boolean;
}

export interface ToolVariantAuditReport {
  toolName: string;
  variant: ToolVariant;
  healthy: boolean;
  issueCodes: string[];
}

export function evaluateToolVariantAudit(input: ToolVariantAuditInput): ToolVariantAuditReport {
  const toolName = input.toolName.trim();
  const issueCodes: string[] = [];

  if (!toolName) {
    issueCodes.push('missing_tool_name');
  }

  return {
    toolName,
    variant: getToolVariant(toolName),
    healthy: issueCodes.length === 0,
    issueCodes,
  };
}
