# 智能体编排展示增强计划

> 日期：2026-11-30
> 分支：feat/agent-orchestration-enhancement
> 状态：已完成（M1–M4 全部完成，2026-11-30）

## 1. 背景与目标

参考 deepseek-harness 项目的先进模式，对 Sage 的智能体调用展示和编排协作能力进行增强。

### 优化目标

1. **工具调用可视化增强**：新增工具变体系统，不同工具类型有专属图标/颜色/摘要
2. **推理过程可见化**：新增 ReasoningRow 组件，支持折叠/展开智能体推理过程
3. **任务依赖图可视化**：新增 DAG 图展示任务间 blocked_by 关系
4. **子智能体报告工具**：支持子智能体向父智能体报告中间结果

## 2. 涉及的文件与模块

### 前端

| 文件 | 变更类型 | 说明 |
|------|----------|------|
| `src/widgets/chat/toolRenderers/variants.ts` | 新增 | 工具变体定义（图标/颜色/摘要） |
| `src/widgets/chat/toolRenderers/registry.ts` | 修改 | 集成变体系统 |
| `src/widgets/chat/toolRenderers/ToolCallCard.tsx` | 修改 | 使用变体样式 |
| `src/widgets/chat/ReasoningRow.tsx` | 新增 | 推理过程展示组件 |
| `src/widgets/chat/ActiveAgentIndicator.tsx` | 修改 | 集成推理展示 |
| `src/widgets/orchestration/TaskDependencyGraph.tsx` | 新增 | DAG 可视化组件 |
| `src/widgets/orchestration/LaneDetailDrawer.tsx` | 修改 | 集成依赖图 |

### 后端

| 文件 | 变更类型 | 说明 |
|------|----------|------|
| `backend/orchestration/subagent_runner.py` | 修改 | 支持报告工具 |
| `backend/tools/report_tool.py` | 新增 | 子智能体报告工具 |
| `backend/orchestration/models.py` | 修改 | 新增 ReportEvent 模型 |

## 3. 技术方案

### 3.1 工具变体系统

```typescript
// variants.ts
export type ToolVariant = 'search' | 'read' | 'write' | 'edit' | 'code' | 'network' | 'memory' | 'default';

export interface ToolVariantConfig {
  icon: ComponentType<LucideProps>;
  color: string;
  bgColor: string;
  summaryFn: (args: Record<string, unknown>) => string;
}

// 工具名到变体的映射
const TOOL_VARIANT_MAP: Record<string, ToolVariant> = {
  web_search: 'search',
  web_fetch: 'search',
  read_file: 'read',
  list_dir: 'read',
  write_file: 'write',
  edit_file: 'edit',
  bash: 'code',
  http_download: 'network',
  memory_search: 'memory',
  memory_save: 'memory',
};
```

### 3.2 推理过程展示

```typescript
// ReasoningRow.tsx
interface ReasoningRowProps {
  content: string;
  isStreaming: boolean;
  defaultExpanded?: boolean;
}

// 使用 Disclosure 模式
// 折叠：显示首行/最新行
// 展开：完整推理文本 + 自动滚动
```

### 3.3 任务依赖图

```typescript
// TaskDependencyGraph.tsx
interface TaskDependencyGraphProps {
  tasks: Task[];
  activeTaskId?: string;
  onTaskClick?: (taskId: string) => void;
}

// 使用 SVG 绘制 DAG
// 节点：taskId + 状态颜色
// 边：依赖方向箭头
// 布局：简单的层级布局算法
```

### 3.4 子智能体报告工具

```python
# report_tool.py
@tool("report_to_parent")
async def report_to_parent(
    message: str,
    data: dict | None = None,
    requires_ack: bool = False
) -> dict:
    """子智能体向父智能体报告进度或结果"""
    # 通过 SubagentEventSink 发送报告事件
    # 父智能体可选择性响应
```

## 4. 实施步骤

### M1：工具变体系统（1-2 天）
- [x] 创建 `variants.ts`，定义 8 种变体配置
- [x] 修改 `registry.ts`，集成变体映射
- [x] 修改 `ToolCallCard.tsx`，使用变体样式
- [x] 修改 BashToolRenderer / FileWriteToolRenderer / WebSearchToolRenderer 传入 toolName
- [x] 验证：typecheck 通过

### M2：推理过程展示（1-2 天）
- [x] 增强 ThinkingPanel 折叠预览（流式=最新行，完成=首行）
- [x] 验证：typecheck 通过

### M3：任务依赖图可视化（2-3 天）
- [x] 添加 `blocked_by?: string[]` 和 `label?: string` 到 TaskSummary
- [x] 创建 `TaskDependencyGraph.tsx` 组件（SVG DAG + 层级布局）
- [x] 集成到 `LaneDetailDrawer.tsx`（peerTasks 查找 + 依赖图区段）
- [x] 验证：typecheck 通过

### M4：子智能体报告工具（2-3 天）
- [x] 实现 `ReportTool`（report_tool.py）
- [x] 注册到 subagent bundle（tool_bundles.py）
- [x] 验证：工具 schema + execute 正确

## 5. 风险评估与依赖

### 风险

| 风险 | 影响 | 缓解措施 |
|------|------|----------|
| DAG 布局算法复杂 | 性能问题 | 限制最大节点数，使用虚拟滚动 |
| 推理流式数据量大 | 内存压力 | 限制最大缓冲大小，旧内容滚动移除 |
| 报告工具滥用 | 事件泛滥 | 添加频率限制（每子任务最多 50 次报告） |

### 依赖

- 前端：Lucide React 图标库（已有）
- 后端：现有 SubagentEventSink 机制
- 无新增外部依赖

## 6. 验收标准

1. 工具调用卡片显示对应变体的图标和颜色
2. 推理过程可折叠/展开，流式时自动滚动
3. 任务依赖图正确显示 DAG 关系，支持点击跳转
4. 子智能体可通过报告工具向父智能体发送消息

## 7. 后续演进

- Phase 2：持续后台智能体支持
- Phase 3：工具呈现模式（native/code/both）
- Phase 4：智能体 Fork 播种机制
- Phase 5：插件式 UI Slot 系统
