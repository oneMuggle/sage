/**
 * TaskDependencyGraph — SVG DAG visualisation for planner-decomposed tasks.
 *
 * Renders task nodes in topological layers (root tasks at top, dependents
 * below) with bezier edges encoding blocked_by relationships.
 *
 * Layout algorithm:
 *   1. Compute in-degree per task (count of blocked_by entries that exist).
 *   2. Kahn's algorithm → assign layer = max(layer of deps) + 1.
 *   3. Within each layer, sort by task_id for stable ordering.
 *   4. Centre nodes horizontally; vertical spacing by layer.
 *
 * Gracefully handles missing `blocked_by` (renders as flat list, no edges).
 */

import { memo, useMemo } from 'react';

import type { TaskSummary } from '../../shared/api/orchEvents';

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface TaskDependencyGraphProps {
  tasks: TaskSummary[];
  /** Highlight this task (e.g. the one the drawer is focused on). */
  activeTaskId?: string;
  onTaskClick?: (taskId: string) => void;
}

// ---------------------------------------------------------------------------
// Status → visual mapping
// ---------------------------------------------------------------------------

const STATUS_FILL: Record<TaskSummary['status'], string> = {
  pending: '#6b7280',
  planned: '#9ca3af',
  queued: '#a78bfa',
  running: '#3b82f6',
  retrying: '#f59e0b',
  succeeded: '#10b981',
  completed: '#10b981',
  failed: '#ef4444',
  cancelled: '#9ca3af',
  waiting_input: '#f59e0b',
  waiting_approval: '#f59e0b',
  blocked: '#f97316',
};

const STATUS_RING: Record<TaskSummary['status'], string> = {
  pending: '#d1d5db',
  planned: '#d1d5db',
  queued: '#c4b5fd',
  running: '#93c5fd',
  retrying: '#fcd34d',
  succeeded: '#6ee7b7',
  completed: '#6ee7b7',
  failed: '#fca5a5',
  cancelled: '#d1d5db',
  waiting_input: '#fcd34d',
  waiting_approval: '#fcd34d',
  blocked: '#fdba74',
};

// ---------------------------------------------------------------------------
// Layout constants
// ---------------------------------------------------------------------------

const NODE_W = 140;
const NODE_H = 40;
const NODE_RX = 8;
const GAP_X = 24;
const GAP_Y = 36;
const PAD = 16;

// ---------------------------------------------------------------------------
// Layout helpers
// ---------------------------------------------------------------------------

interface LaidOutNode {
  task: TaskSummary;
  x: number;
  y: number;
  layer: number;
}

interface Edge {
  from: LaidOutNode;
  to: LaidOutNode;
}

/** Kahn's algorithm → layer assignment (longest-path layering). */
function computeLayers(tasks: TaskSummary[]): Map<string, number> {
  const ids = new Set(tasks.map((t) => t.task_id));
  const inDegree = new Map<string, number>();
  const adj = new Map<string, string[]>();

  for (const t of tasks) {
    inDegree.set(t.task_id, 0);
    adj.set(t.task_id, []);
  }

  for (const t of tasks) {
    const deps = (t.blocked_by ?? []).filter((id) => ids.has(id));
    inDegree.set(t.task_id, deps.length);
    for (const dep of deps) {
      adj.get(dep)?.push(t.task_id);
    }
  }

  const layerOf = new Map<string, number>();
  const queue: string[] = [];

  for (const [id, deg] of inDegree) {
    if (deg === 0) {
      queue.push(id);
      layerOf.set(id, 0);
    }
  }

  while (queue.length > 0) {
    const id = queue.shift()!;
    const myLayer = layerOf.get(id) ?? 0;
    for (const next of adj.get(id) ?? []) {
      const prevLayer = layerOf.get(next) ?? 0;
      layerOf.set(next, Math.max(prevLayer, myLayer + 1));
      const newDeg = (inDegree.get(next) ?? 1) - 1;
      inDegree.set(next, newDeg);
      if (newDeg === 0) queue.push(next);
    }
  }

  // Any task still unassigned (cycle or orphan) → fallback layer 0
  for (const t of tasks) {
    if (!layerOf.has(t.task_id)) layerOf.set(t.task_id, 0);
  }

  return layerOf;
}

function layoutGraph(tasks: TaskSummary[]): { nodes: LaidOutNode[]; edges: Edge[]; width: number; height: number } {
  if (tasks.length === 0) {
    return { nodes: [], edges: [], width: 0, height: 0 };
  }

  const layerOf = computeLayers(tasks);
  const byLayer = new Map<number, TaskSummary[]>();
  for (const t of tasks) {
    const layer = layerOf.get(t.task_id) ?? 0;
    const arr = byLayer.get(layer) ?? [];
    arr.push(t);
    byLayer.set(layer, arr);
  }

  const maxLayer = Math.max(...byLayer.keys());
  const maxCols = Math.max(...[...byLayer.values()].map((arr) => arr.length));

  const nodes: LaidOutNode[] = [];
  const nodeById = new Map<string, LaidOutNode>();

  for (let layer = 0; layer <= maxLayer; layer++) {
    const row = (byLayer.get(layer) ?? []).sort((a, b) => a.task_id.localeCompare(b.task_id));
    const rowWidth = row.length * NODE_W + (row.length - 1) * GAP_X;
    const totalWidth = maxCols * NODE_W + (maxCols - 1) * GAP_X;
    const offsetX = (totalWidth - rowWidth) / 2;

    for (let col = 0; col < row.length; col++) {
      const task = row[col];
      const x = PAD + offsetX + col * (NODE_W + GAP_X);
      const y = PAD + layer * (NODE_H + GAP_Y);
      const node: LaidOutNode = { task, x, y, layer };
      nodes.push(node);
      nodeById.set(task.task_id, node);
    }
  }

  const edges: Edge[] = [];
  for (const node of nodes) {
    for (const depId of node.task.blocked_by ?? []) {
      const from = nodeById.get(depId);
      if (from) edges.push({ from, to: node });
    }
  }

  const width = PAD * 2 + maxCols * NODE_W + (maxCols - 1) * GAP_X;
  const height = PAD * 2 + (maxLayer + 1) * NODE_H + maxLayer * GAP_Y;
  return { nodes, edges, width, height };
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export const TaskDependencyGraph = memo(function TaskDependencyGraph({
  tasks,
  activeTaskId,
  onTaskClick,
}: TaskDependencyGraphProps) {
  const { nodes, edges, width, height } = useMemo(() => layoutGraph(tasks), [tasks]);

  if (tasks.length === 0) {
    return (
      <div className="text-ui-sm text-muted py-4 text-center">暂无任务依赖数据</div>
    );
  }

  return (
    <div
      className="overflow-x-auto rounded-radius-sm border border-border bg-bg-subtle/50"
      data-testid="task-dependency-graph"
    >
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        className="block"
        role="img"
        aria-label="任务依赖关系图"
      >
        {/* Edges — bezier curves from parent bottom-centre to child top-centre */}
        {edges.map(({ from, to }, idx) => {
          const x1 = from.x + NODE_W / 2;
          const y1 = from.y + NODE_H;
          const x2 = to.x + NODE_W / 2;
          const y2 = to.y;
          const cy = (y1 + y2) / 2;
          const d = `M${x1},${y1} C${x1},${cy} ${x2},${cy} ${x2},${y2}`;
          return (
            <path
              key={idx}
              d={d}
              fill="none"
              stroke="#94a3b8"
              strokeWidth={1.5}
              markerEnd="url(#arrowhead)"
            />
          );
        })}

        {/* Arrowhead marker */}
        <defs>
          <marker
            id="arrowhead"
            markerWidth="6"
            markerHeight="5"
            refX="5"
            refY="2.5"
            orient="auto"
          >
            <polygon points="0 0, 6 2.5, 0 5" fill="#94a3b8" />
          </marker>
        </defs>

        {/* Nodes */}
        {nodes.map(({ task, x, y }) => {
          const isActive = task.task_id === activeTaskId;
          const fill = STATUS_FILL[task.status] ?? '#6b7280';
          const ring = STATUS_RING[task.status] ?? '#d1d5db';
          const label = task.label ?? task.task_id;
          const truncated = label.length > 16 ? label.slice(0, 15) + '…' : label;

          return (
            <g
              key={task.task_id}
              transform={`translate(${x},${y})`}
              onClick={() => onTaskClick?.(task.task_id)}
              className={onTaskClick ? 'cursor-pointer' : ''}
              role={onTaskClick ? 'button' : undefined}
            >
              {/* Active ring */}
              {isActive && (
                <rect
                  x={-3}
                  y={-3}
                  width={NODE_W + 6}
                  height={NODE_H + 6}
                  rx={NODE_RX + 2}
                  fill="none"
                  stroke="#3b82f6"
                  strokeWidth={2}
                  strokeDasharray="4 2"
                />
              )}
              {/* Node body */}
              <rect
                width={NODE_W}
                height={NODE_H}
                rx={NODE_RX}
                fill={fill}
                stroke={ring}
                strokeWidth={1.5}
              />
              {/* Label */}
              <text
                x={NODE_W / 2}
                y={NODE_H / 2 + 1}
                textAnchor="middle"
                dominantBaseline="middle"
                fill="white"
                fontSize={11}
                fontFamily="system-ui, sans-serif"
                fontWeight={500}
              >
                {truncated}
              </text>
              {/* Status dot */}
              <circle cx={NODE_W - 8} cy={8} r={3} fill={ring} />
            </g>
          );
        })}
      </svg>
    </div>
  );
});
