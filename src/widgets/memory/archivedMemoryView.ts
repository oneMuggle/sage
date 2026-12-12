/**
 * P2: 已归档（软失效）记忆的只读视图映射。
 *
 * 归档端点返回的行不参与召回/删除，但 UI 复用 MemoryItemCard 展示，
 * 需要补齐 Memory 形状（tags/access_count）并标注来源为 'archived'。
 */
import { memoryApi, type Memory } from '../../shared/api';
import type { ArchivedMemory } from '../../shared/api/memoryApi';

export function mapArchivedMemories(items: ArchivedMemory[]): Memory[] {
  return items.map((it) => ({
    id: it.id,
    content: it.content,
    memory_type: it.memoryType,
    source: 'archived',
    layer: 'archived',
    importance: it.importance ?? 0,
    tags: [],
    access_count: 0,
    // 展示真实创建时间（列表排序仍由后端按归档时间倒序）；归属层保留供徽章。
    created_at_ms: it.createdAtMs,
    created_at: Math.floor(it.createdAtMs / 1000),
    agent_id: it.agentId ?? undefined,
  }));
}

/** P2: 拉取归档首页并映射为 Memory 形状（只读视图，单页 100 条足够）。 */
export async function fetchArchivedPage(
  pageSize: number,
  signal: AbortSignal,
): Promise<{ memories: Memory[]; total: number }> {
  const res = await memoryApi.getArchivedMemories(1, pageSize, { signal });
  return { memories: mapArchivedMemories(res.items), total: res.total };
}
