/**
 * AgentToolGroup — 多智能体并行时，将同一 agent 产生的工具调用分组展示。
 * 可折叠容器，头部显示智能体名称 + 工具调用数。
 */
import { ChevronDown, ChevronRight, Brain, Search, Code2, BookOpen } from 'lucide-react';
import type { LucideProps } from 'lucide-react';
import { useState } from 'react';
import type { ComponentType } from 'react';

import type { ToolCall } from '../../shared/lib/store';

const AGENT_LABEL: Record<string, string> = {
  primary: '主助手',
  researcher: '研究助手',
  coder: '编码助手',
  memory_manager: '记忆管理',
};

const AGENT_ICON: Record<string, ComponentType<LucideProps>> = {
  primary: Brain,
  researcher: Search,
  coder: Code2,
  memory_manager: BookOpen,
};

const AGENT_COLOR: Record<string, string> = {
  primary: 'text-blue-500',
  researcher: 'text-green-500',
  coder: 'text-purple-500',
  memory_manager: 'text-orange-500',
};

interface AgentToolGroupProps {
  agentId: string;
  count: number;
  /** 是否有运行中的工具调用（无 result 的） */
  hasRunning?: boolean;
  children: React.ReactNode;
}

export function AgentToolGroup({ agentId, count, hasRunning, children }: AgentToolGroupProps) {
  const [collapsed, setCollapsed] = useState(!hasRunning);
  const label = AGENT_LABEL[agentId] ?? agentId;
  const Icon = AGENT_ICON[agentId] ?? Brain;
  const color = AGENT_COLOR[agentId] ?? 'text-text-muted';

  return (
    <div className="rounded border border-border overflow-hidden" data-testid="agent-tool-group">
      <div
        role="button"
        tabIndex={0}
        onClick={() => setCollapsed((v) => !v)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            setCollapsed((v) => !v);
          }
        }}
        className="flex items-center gap-1.5 px-2 py-1 bg-bg-subtle hover:bg-bg-hover transition-colors cursor-pointer"
        aria-expanded={!collapsed}
      >
        {collapsed ? (
          <ChevronRight className="w-3 h-3 text-text-muted shrink-0" />
        ) : (
          <ChevronDown className="w-3 h-3 text-text-muted shrink-0" />
        )}
        <Icon className={`w-3.5 h-3.5 shrink-0 ${color}`} />
        <span className="text-ui-sm font-medium">{label}</span>
        <span className="text-ui-xs text-text-muted">
          {count} 个工具调用
          {hasRunning && !collapsed && (
            <span className="inline-block w-1.5 h-1.5 rounded-full bg-info ml-1.5 animate-pulse" />
          )}
        </span>
      </div>
      {!collapsed && <div className="p-1.5 flex flex-col gap-1.5">{children}</div>}
    </div>
  );
}

/** 将工具调用数组按 agentId 分组，返回有序分组结构 */
export interface AgentGroup {
  agentId: string;
  toolCalls: { tc: ToolCall; idx: number }[];
  hasRunning: boolean;
}

export function groupToolCallsByAgent(toolCalls: ToolCall[]): AgentGroup[] | null {
  const hasAgentIds = toolCalls.some((tc) => tc.agentId);
  if (!hasAgentIds) return null;

  const groupMap = new Map<string, AgentGroup>();
  for (let i = 0; i < toolCalls.length; i++) {
    const tc = toolCalls[i];
    const agentId = tc.agentId ?? '__unassigned__';
    let group = groupMap.get(agentId);
    if (!group) {
      group = { agentId, toolCalls: [], hasRunning: false };
      groupMap.set(agentId, group);
    }
    group.toolCalls.push({ tc, idx: i });
    if (tc.result === undefined) group.hasRunning = true;
  }

  return Array.from(groupMap.values());
}
