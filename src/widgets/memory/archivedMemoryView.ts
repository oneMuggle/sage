/**
 * P2: 已归档（软失效）记忆的只读视图映射。
 *
 * 归档端点返回的行不参与召回/删除，但 UI 复用 MemoryItemCard 展示，
 * 需要补齐 Memory 形状（tags/access_count）并标注来源为 'archived'。
 */
import type { Memory } from '../../shared/api';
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
    // 归档视图按归档时间排序/展示；保留 created_at 秒级副本供通用渲染。
    created_at_ms: it.archivedAtMs,
    created_at: Math.floor(it.archivedAtMs / 1000),
  }));
}
