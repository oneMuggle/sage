# 记忆 P3：归档恢复闭环 + 语义更新阈值收紧

> **实施者注意**：本计划在 `feat/memory-p3-archive-restore` worktree（基于 origin/main）执行；步骤与提交逐个勾选。TDD：先写失败测试再实现。

## 背景与目标

P2 已交付归档只读视图（`GET /memory/archived`，main #3718 / win7 #3721），但端点头注释明确留白——「不提供恢复/删除入口（恢复语义留待后续批次）」。实际痛点：

1. 语义更新/质量合并/容量修剪都会把行写成软失效（`invalid_at` + `is_valid=0`），内容和 FTS 行保留（`semantic.invalidate` 注释：「内容供审计与恢复」）。但用户目前**只能看、不能找回**——误归档（如 semantic 容量上限、低质量合并误伤）无纠错路径。
2. `SEMANTIC_UPDATE_THRESHOLD = 0.90`（`backend/memory/conflict.py:52`）偏松：相近但取值不同的事实（如路径 `/a/sage-v1` vs `/a/sage-v2`）会被判 UPDATE 吞并。诊断建议收紧到 0.92–0.94。

**目标**：
- `POST /memory/archived/restore` 恢复单条归档记忆，恢复后立即重新进入召回。
- 记忆页「已归档」视图每行提供「恢复」按钮。
- `SEMANTIC_UPDATE_THRESHOLD` 0.90 → **0.93**（`SEMANTIC_TARGET_MARGIN` 0.02 不变）。

**已验证的前提**（实施时无需再查）：
- episodic 检索（含 FTS）全部过滤 `is_valid = 1 AND invalid_at IS NULL`（`episodic.py:361/475/566`）；软失效只 UPDATE 不动 FTS 行（`evolution.py:613/706/781`）→ 恢复即重新可检索。
- semantic FTS 行保留，检索过滤 `ms.invalid_at IS NULL`（`semantic.py:346/448/520`）→ 恢复同理。
- 向量缺失由 `MemoryAdapter` 后台 `backfill_from_tables` 懒补齐（`adapter.py:160-176`），恢复端点**不需要**处理向量。

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/api/legacy_memory_archive_routes.py` | +`POST /memory/archived/restore` |
| `backend/tests/api/test_memory_archive_routes.py` | +3 用例（恢复 episodic / 恢复 semantic / 404） |
| `backend/memory/conflict.py` | 阈值 0.90 → 0.93 |
| `backend/tests/unit/test_memory_conflict_semantic.py` | 校准 0.905 用例，补 0.935 用例 |
| `electron/commandRoutes/memory.ts` + `electron/ipc-manifest.json` | IPC `restore_archived_memory` |
| `electron/__tests__/commands.test.ts` | 契约用例 |
| `src/shared/api/memoryApi.ts` | `restoreArchivedMemory(memoryType, memoryId)` |
| `src/shared/api/demoInterceptors.ts` | demo handler（返回 `restored:false`） |
| `src/widgets/memory/archivedMemoryView.ts` | `restoreArchived(memory)` 包装（调 API + 错误归类），避免 MemoryBrowser 超行 |
| `src/widgets/memory/MemoryItemCard.tsx` | 可选 `onRestore`；`source==='archived'` 时渲染「恢复」按钮 |
| `src/widgets/memory/MemoryBrowser.tsx` | 归档视图传 `onRestore`（handler 仅 3-4 行，逻辑在 archivedMemoryView） |
| `src/widgets/memory/__tests__/MemoryBrowser.archive.test.tsx` | 恢复按钮出现/点击调用/成功后刷新；404 提示 |
| `docs/technical/145-memory-quality-optimization.md` §11 + README | 归档 |
| `architecture-baseline.json` | 按实测棘轮（预计 MemoryItemCard/commands.test.ts/memoryApi 增长） |

⚠️ `MemoryBrowser.tsx` 当前 789 行（上限 800）——恢复逻辑必须放 `archivedMemoryView.ts`，浏览器只允许加 3-4 行。

## 技术方案

### 恢复端点

```python
# legacy_memory_archive_routes.py
from pydantic import BaseModel  # py38 + pydantic v1/v2 皆兼容
from typing import Literal

class RestoreArchivedRequest(BaseModel):
    memory_type: Literal["episodic", "semantic"]
    memory_id: str

@router.post("/memory/archived/restore")
@with_db_lock
def restore_archived_memory(payload: RestoreArchivedRequest):
    conn = get_memory_manager().episodic.db.get_connection()
    try:
        if payload.memory_type == "episodic":
            cur = conn.execute(
                "UPDATE memories_episodic SET is_valid = 1, invalid_at = NULL "
                "WHERE id = ? AND is_valid = 0 AND invalid_at IS NOT NULL",
                [payload.memory_id],
            )
        else:
            cur = conn.execute(
                "UPDATE memories_semantic SET invalid_at = NULL "
                "WHERE id = ? AND invalid_at IS NOT NULL",
                [payload.memory_id],
            )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="归档记忆不存在或已恢复")
        return {"restored": True, "memory_type": payload.memory_type,
                "memory_id": payload.memory_id}
    except HTTPException:
        raise
    except Exception:
        logger.exception("failed to restore archived memory")
        raise HTTPException(status_code=500, detail="恢复归档记忆失败")
```

注意：用户删除行（`is_valid=0 AND invalid_at IS NULL`）不可恢复（WHERE 条件天然排除），语义正确。

### 前端

- `memoryApi.restoreArchivedMemory(memoryType, memoryId)` → `invoke('restore_archived_memory', {...})`，coerce `{restored: boolean}`；404 走 `handleApiError`。
- `archivedMemoryView.ts`：
  ```ts
  export async function restoreArchived(memory: Memory): Promise<boolean> {
    const type = memory.memory_type === 'semantic' ? 'semantic' : 'episodic';
    const res = await memoryApi.restoreArchivedMemory(type, memory.id);
    return res.restored;
  }
  ```
- `MemoryItemCard`：props 增加 `onRestore?: (memory: Memory) => void | Promise<void>`；在删除按钮的位置，`source === 'archived'` 时渲染「恢复」按钮（`data-testid={memory-restore-${id}}`），带 loading 态；归档行**仍然不渲染删除**。
- `MemoryBrowser` 归档视图：`onRestore={(m) => void handleArchivedRestore(m)}`；handler 定义在组件内 3-4 行：
  ```ts
  const handleArchivedRestore = useCallback(async (m: Memory) => {
    try { await restoreArchived(m); toast.success('已恢复'); void loadMemories(); }
    catch { toast.error('恢复失败'); }
  }, [loadMemories]);
  ```
  （若超 800 行，把 toast/重载也移入 archivedMemoryView 的包装并传入回调。）

### 阈值

`conflict.py`: `SEMANTIC_UPDATE_THRESHOLD = 0.90` → `0.93`，更新注释（0.92–0.94 区间取值理由：减少近义不似事实的 UPDATE 吞并；留 margin 0.02 不变）。

### 测试要点

后端（`test_memory_archive_routes.py`）：
1. 插入归档 episodic → restore → 行 `is_valid=1, invalid_at=NULL`，且重新出现在 `episodic.get_recent()`；返回 `{restored: true}`。
2. 归档 semantic → restore → `invalid_at IS NULL`；`semantic.search('关键词')` 可命中。
3. 恢复不存在/未归档行 → HTTPException 404；用户删除行（is_valid=0, invalid_at NULL）不可恢复（404）。

conflict（`test_memory_conflict_semantic.py`）：
- 0.905 余弦案例：原期望 UPDATE → 改为期望**不** UPDATE（低于 0.93）。
- 新增 0.935 余弦案例 → UPDATE。
- `VEC_NEAR_ABOVE` 注释与常量同步改（0.905 → 0.935）。

前端：
- 归档视图出现 `memory-restore-a1`、**不**出现 `memory-delete-a1`；点击调用 `restoreArchivedMemory('episodic','a1')` 成功后重新拉取归档列表。
- IPC 契约：`restore_archived_memory` method POST `/memory/archived/restore`。

## 实施步骤

- [x] 1. 开 worktree：`git worktree add .worktrees/feat-memory-p3-archive-restore -b feat/memory-p3-archive-restore origin/main`
- [x] 2. 后端端点 TDD（3 用例 → 实现 → 通过）
- [x] 3. conflict 阈值 + 测试校准
- [x] 4. 前端 API + IPC + manifest（契约测试先行）
- [x] 5. 卡片/浏览器恢复按钮 TDD
- [x] 6. demo handler
- [ ] 7. 全量验证：后端记忆/冲突/评测目标集、py38 编译 + ruff、前端记忆目录 + Electron 契约、tsc、eslint、build、architecture-check
- [x] 8. 文档 §145 §11 + README，基线棘轮
- [ ] 9. 推送 → PR（base main）→ CI 监控 → 合并 → win7 cherry-pick 同步

## 风险评估

- **episodic 恢复后 FTS 检索**：FTS 行未删且检索过滤 is_valid → 恢复即检索；测试用例 1 直接断言 `get_recent` 列表包含。
- **语义阈值上调**：误 UPDATE 减少，代价是更多 ADD（近重复行）——由 P0 批内去重（规范化完全相等）+ NOOP 0.97 兜底；评测第 9 类 `candidates` 不依赖该阈值。
- **py38/pydantic v1**：body model 仅用 `Literal`/`str`，两版兼容。
- **800 行红线**：MemoryBrowser 789，恢复逻辑下沉 archivedMemoryView；MemoryItemCard 657 有充足余量。
- **demo 模式**：归档列表在 demo 恒空，恢复 handler 返回 `{restored:false}` 即可（不可达路径的契约占位）。

## 回滚

单条恢复是低风险可逆操作（恢复后可再次被正常治理流程归档/失效）；端点/按钮删除即回到 P2 状态。
