"""Memory Adapter - 记忆端口适配器

将 MemoryPort 协议适配到现有的 MemoryManager 实现。
集成向量检索：store() 自动生成 embedding，retrieve() 包含向量搜索结果。
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
from typing import Any, Dict, List, Optional

from backend.domain.memory import MemoryContext
from backend.memory import ConsolidationPipeline, MemoryManager
from backend.memory.auto_tag import extract_tags
<<<<<<< HEAD
from backend.memory.embedder_factory import (
    get_shared_embedder,
    set_shared_embedder,
)
=======
from backend.memory.embedder_factory import get_shared_embedder, set_shared_embedder
>>>>>>> origin/main
from backend.memory.manager import classify_memory_type
from backend.memory.vector_store import VectorStore

logger = logging.getLogger(__name__)


def _extract_query_tags(query: str, max_tags: int = 5) -> List[str]:
    """从自由文本 query 中提取标签（用于 tag_graph 查询）。

    与存储侧 ``auto_tag.derive_tags`` 共用 ``auto_tag.extract_tags``——同一段
    文本在两侧得到同一个标签集合（查询侧上限更大，故查询标签 ⊇ 存储标签），
    图谱的「标签 → 记忆」和「查询 → 标签」两端才对得上，共现边才建得起来。

    Args:
        query: 用户查询文本
        max_tags: 最多返回的标签数

    Returns:
        标签列表（可能为空）
    """
    return extract_tags(query, max_tags)


def _prefer_observations_enabled() -> bool:
    """M3 prefer_observations 开关（缺省关；SAGE_PREFER_OBSERVATIONS=1 开启）。

    开启时：返回 observation 的同时抑制其证据来源原始事实的重复命中
    （信念 + 原文不双份注入）。
    """
    return os.environ.get("SAGE_PREFER_OBSERVATIONS", "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )


def _temporal_sort_key(item: dict) -> float:
    """时间窗内重排的排序键：优先 final_score，其次 composite/rrf。"""
    for key in ("final_score", "composite_score", "rrf_score"):
        value = item.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


class MemoryAdapter:
    """记忆端口适配器 - 将 MemoryPort 适配到现有的 MemoryManager

    这个适配器将六边形架构的 MemoryPort 协议桥接到现有的 MemoryManager 实现,
    使得 ChatService 可以通过标准接口使用记忆系统。

    集成:
    - MemoryManager: 三层记忆（Working/Episodic/Semantic）
    - VectorStore: sqlite-vec 向量检索
    - ConsolidationPipeline: 工作记忆压缩

    Attributes:
        memory_manager: 现有的 MemoryManager 实例
        consolidation: 记忆压缩管道
        vector_store: 向量存储（sqlite-vec）
        embedder: 文本向量化器
    """

    def __init__(self, memory_manager: MemoryManager, user_profile=None, embedder=None):
        """初始化记忆适配器

        Args:
            memory_manager: MemoryManager 实例,提供三层记忆的管理功能
            user_profile: 可选 UserProfileStore 实例;缺省用全局单例
                ``get_user_profile()``（与 get_memory_manager 同模式）。
            embedder: 可选 Embedder 注入（离线评测/测试的确定性注入）；
                缺省用进程级共享单例。
        """
        self.memory_manager = memory_manager
        self.consolidation = ConsolidationPipeline(
            summary_store=getattr(memory_manager, "summary_store", None)
        )
        # E9-1 (P9) + Round 1: 嵌入器工厂 —— 缺省 HashEmbedder (零依赖);
        # SAGE_EMBEDDER=onnx 且模型文件就位时升级为 ONNX 语义嵌入 (512 维);
        # SAGE_EMBEDDER=model 且端点配置时升级为 HTTP 语义嵌入 (ModelEmbedder)。
        # 走进程级共享单例 —— 冲突消解的语义判定要用同一个实例，
        # 否则 ONNX 模型会被重复加载一份（~40 MB）。
        self.embedder = embedder if embedder is not None else get_shared_embedder()
        # Round 1: 向量回填线程一次性标志（防重入）
        self._backfill_started = False
        # 用户画像（USER.md 概念）: 缺省惰性取全局单例,失败时降级为 None
        self.user_profile = user_profile
        if self.user_profile is None:
            try:
                from backend.memory.user_profile import get_user_profile

                self.user_profile = get_user_profile()
            except Exception as exc:  # pragma: no cover - 防御性兜底
                logger.warning(f"UserProfileStore 初始化失败: {exc}")
                self.user_profile = None

        # 初始化向量存储（需要 Database 实例）
        # 从 MemoryManager 中获取 db（EpisodicMemory 持有 db 引用）
        self.vector_store = None
        # M3 观察层存储（惰性构造；见 _get_observation_store）
        self._observation_store = None
        # M4 实体图谱 / 预写答案页存储（惰性构造）
        self._entity_graph_store = None
        self._pages_store = None
        try:
            db = getattr(memory_manager.episodic, "db", None)
            if db is not None and hasattr(db, "get_connection"):
                table_name = (
                    "memories_vec"
                    if self.embedder.dimensions == 256
                    else f"memories_vec_{self.embedder.dimensions}"
                )
                self.vector_store = VectorStore(
                    db, self.embedder, table_name=table_name
                )
                logger.info("VectorStore 已初始化（sqlite-vec 向量检索）")
        except (AttributeError, TypeError):
            # 测试中使用 Mock MemoryManager 时可能没有 episodic 属性
            pass
        if self.vector_store is None:
            logger.debug("VectorStore 未初始化：无可用 Database 实例")

    def _recall_db(self):
        """取召回事件落库用的 Database 实例。

        MemoryManager 的 episodic 层持有 db 引用（与 __init__ 里建 VectorStore
        同源）。取不到时返回 None —— 召回事件落库是 best-effort，没有库就
        只留内存日志。
        """
        try:
            db = getattr(self.memory_manager.episodic, "db", None)
        except AttributeError:
            return None
        if db is None or not hasattr(db, "get_connection"):
            return None
        return db

    def _get_observation_store(self):
        """M3：惰性构造观察层存储；db 不可用/初始化失败返回 None。"""
        store = getattr(self, "_observation_store", None)
        if store is not None:
            return store
        db = self._recall_db()
        if db is None:
            return None
        try:
            from backend.memory.observation import ObservationStore

            store = ObservationStore(db)
        except Exception as exc:  # noqa: BLE001 — 观察层不可用不阻塞检索
            logger.debug(f"观察层存储初始化失败: {exc}")
            return None
        self._observation_store = store
        return store

    def _get_entity_graph_store(self):
        """M4：惰性构造实体图谱存储；db 不可用/初始化失败返回 None。"""
        store = getattr(self, "_entity_graph_store", None)
        if store is not None:
            return store
        db = self._recall_db()
        if db is None:
            return None
        try:
            from backend.memory.entity_graph import EntityGraphStore

            store = EntityGraphStore(db)
        except Exception as exc:  # noqa: BLE001 — 图谱不可用不阻塞主流程
            logger.debug(f"实体图谱存储初始化失败: {exc}")
            return None
        self._entity_graph_store = store
        return store

    def _get_pages_store(self):
        """M4：惰性构造预写答案页存储；db 不可用/初始化失败返回 None。"""
        store = getattr(self, "_pages_store", None)
        if store is not None:
            return store
        db = self._recall_db()
        if db is None:
            return None
        try:
            from backend.memory.pages import PagesStore

            store = PagesStore(db)
        except Exception as exc:  # noqa: BLE001 — 页面不可用不阻塞主流程
            logger.debug(f"预写答案页存储初始化失败: {exc}")
            return None
        self._pages_store = store
        return store

    def _link_entities(
        self,
        memory_id: Optional[str],
        memory_type: str,
        entities: Optional[List[str]],
    ) -> None:
        """M4：写入后把实体名链接到记忆（best-effort，不抛异常）。"""
        if not memory_id or not entities or memory_type not in ("episodic", "semantic"):
            return
        store = self._get_entity_graph_store()
        if store is None:
            return
        try:
            row = None
            if memory_type == "episodic":
                row = self.memory_manager.episodic.get_by_id(memory_id)
            else:
                row = self.memory_manager.semantic.get_by_id(memory_id)
            row = row or {}
            store.link_memory(
                memory_id,
                memory_type,
                entities,
                scope=row.get("scope") or "user",
                project_key=row.get("project_key"),
                agent_id=row.get("agent_id"),
            )
        except Exception as exc:  # noqa: BLE001 — 实体链接失败不影响写入
            logger.debug(f"实体链接失败(已忽略): {exc}")

    def _link_causal(
        self, memory_id: Optional[str], caused_by: Optional[str]
    ) -> None:
        """M4 因果边（best-effort）：``caused_by`` 短语经 recall 解析最相关既有
        记忆，写 ``caused_by`` 边（weight 0.5）；解析不到静默跳过。"""
        if not memory_id or not caused_by:
            return
        store = self._get_entity_graph_store()
        if store is None:
            return
        try:
            hits = self.memory_manager.recall(caused_by, limit=3) or {}
            candidates = list(hits.get("episodic") or []) + list(
                hits.get("semantic") or []
            )
            target_id = None
            for cand in candidates:
                cid = str(cand.get("id") or "")
                if cid and cid != str(memory_id):
                    target_id = cid
                    break
            if target_id:
                store.link_memories(memory_id, target_id, "caused_by", 0.5)
        except Exception as exc:  # noqa: BLE001 — 因果边失败不影响写入
            logger.debug(f"因果边写入失败(已忽略): {exc}")

    def reconfigure(self, embedder) -> None:
        """B1 (P11): 热重载嵌入器并按新维度重建向量虚拟表。

        Hash(256) 与 Onnx(512) 维度不同、各用独立表 —— 重配置后旧表的
        向量不迁移 (嵌入语义变更后旧向量无迁移价值), 新写入进新表。

        新嵌入器同时替换进程级共享单例 —— 冲突消解的语义判定随即
        用上新嵌入器（无需重建 resolver）。
        """
        self.embedder = embedder
        set_shared_embedder(embedder)
        table_name = (
            "memories_vec"
            if embedder.dimensions == 256
            else f"memories_vec_{embedder.dimensions}"
        )
        try:
            db = getattr(self.memory_manager.episodic, "db", None)
        except AttributeError:
            db = None
        if db is not None and hasattr(db, "get_connection"):
            self.vector_store = VectorStore(db, embedder, table_name=table_name)
            logger.info(
                "MemoryAdapter 已重配置: embedder=%s table=%s dims=%s",
                type(embedder).__name__,
                table_name,
                embedder.dimensions,
            )
            self._maybe_start_backfill()
        else:
            logger.warning("MemoryAdapter 重配置: 无可用 db, 向量栈未重建")

    def _maybe_start_backfill(self) -> None:
        """存量记忆缺向量时启动一次性后台回填（守护线程，不阻塞启动）。

        触发条件：向量表条目数 < 主表（episodic+semantic）行数 —— 维度
        重建后或语义 Embedder 首次启用后必然成立。上限
        SAGE_VEC_BACKFILL_MAX（默认 2000 条/次），剩余留给下次启动。
        """
        if self._backfill_started or self.vector_store is None:
            return
        try:
            if self.vector_store.pending_backfill_count() <= 0:
                return
        except Exception as e:  # noqa: BLE001 — 回填探测失败不影响主流程
            logger.debug(f"回填探测失败，跳过: {e}")
            return
        self._backfill_started = True
        try:
            max_backfill = int(os.getenv("SAGE_VEC_BACKFILL_MAX", "2000"))
        except ValueError:
            max_backfill = 2000

        def _run_backfill() -> None:
            try:
                self.vector_store.backfill_from_tables(limit=max_backfill)
            except Exception as e:  # noqa: BLE001 — best-effort
                logger.warning(f"向量回填线程异常: {e}")

        threading.Thread(
            target=_run_backfill, name="memory-vec-backfill", daemon=True
        ).start()
        logger.info("检测到存量记忆缺向量，已启动后台回填（上限 %d 条）", max_backfill)

    async def retrieve(
        self,
        query: str,
        session_id: str,
        limit: int = 5,
        agent_id: Optional[str] = None,
    ) -> MemoryContext:
        """检索相关记忆

        多路检索 + RRF 融合：
        1. MemoryManager.recall() — 关键词检索（episodic + semantic）
        2. VectorStore.search() — 向量检索
        3. 两路结果用 RRF 融合，按融合分数排序
        4. 高重要性事实（importance >= 8）提升为核心记忆（core）

        Args:
            query: 查询文本,用于匹配相关记忆
            session_id: 会话 ID,透传给 recall 用于工作记忆的会话级过滤
            limit: 每种记忆类型的返回数量限制,默认 5
            agent_id: M3-Task 4 新增；按专家身份 ∪ 共享层过滤召回。
                None = 不限制（管理口径）；'primary' = 默认助手私有 ∪ 共享。

        Returns:
            MemoryContext: 包含分层记忆的上下文对象
        """
        from backend.memory import scope as memory_scope
        from backend.memory.fusion import reciprocal_rank_fusion
        from backend.memory.scoring import rank_by_composite, rank_v2_enabled

        logger.debug(f"Retrieving memories for query: {query[:50]}...")

        # P1 作用域轴：解析当前会话的项目归属，用于向量命中后的可见性过滤
        # （无归属会话看不到任何 project 记忆；user/global/存量行始终可见）
        current_project_key = memory_scope.resolve_session_project_key(
            getattr(getattr(self.memory_manager, "episodic", None), "db", None),
            session_id,
        )

        # 1. 关键词检索（MemoryManager，工作记忆按 session 隔离）
        keyword_results = self.memory_manager.recall(
            query, limit=limit, session_id=session_id, agent_id=agent_id
        )
        keyword_items = keyword_results.get("episodic", []) + keyword_results.get("semantic", [])

        # 2. 向量检索（VectorStore, 软过滤策略：跨会话知识可召回）
        # Round 1: 语义 Embedder 的 encode 含 HTTP/ONNX 推理 —— 挪线程执行器,
        # 避免阻塞事件循环（test_event_loop_blocking 500ms 延迟门禁）。
        # 优化: 使用 soft_filter=True，不按 session 严格过滤，允许跨会话知识召回
        vector_items: List[dict] = []
        if self.vector_store is not None:
            loop = asyncio.get_running_loop()
            vec_results = await loop.run_in_executor(
                None,
                lambda: self.vector_store.search(
                    query, top_k=limit, session_id=session_id, soft_filter=True
                ),
            )
            for vr in vec_results:
                mem_id = vr["memory_id"]
                mem = self.memory_manager.episodic.get_by_id(mem_id)
                if mem is None:
                    mem = self.memory_manager.semantic.get_by_id(mem_id)
                if mem is not None:
                    # 基础 RRF 分数
                    base_score = 1.0 / (60 + vr.get("distance", 0) * 100)
                    # 软过滤评分：同会话 +50%，跨会话 -30%
                    session_boost = (
                        1.5 if vr.get("session_id") == session_id else 0.7
                    )
                    mem["rrf_score"] = base_score * session_boost
                    vector_items.append(mem)

        # 3. RRF 融合两路结果 (T1, P10): 权重按嵌入器能力重配 ——
        #    语义嵌入 (Onnx, 512 维) 向量路是真语义相似度, 权重压过关键词;
        #    字面哈希 (Hash, 256 维) 与关键词路高度重叠, 跳向量路只用关键词。
        # 优化: HashEmbedder 下跳向量路，避免重复计算
        if not getattr(self.embedder, "is_semantic", False):
            # HashEmbedder：跳向量路，只用关键词。单路 RRF 把关键词名次
            # 落成 rrf_score —— 旧路径直接沿用 keyword_items，rrf_score 缺失
            # 让 relevance 恒为中性 0.5，关键词名次在重排里被整个丢掉
            # （v2 乘性排序同样以名次相关性为基座）。
            fused = reciprocal_rank_fusion([keyword_items], weights=[1.0], k=60)
            variant = "skip-vector"
            weights = [1.0, 0.0]
        else:
            # 语义嵌入：向量权重 0.8
            base_weights = [0.2, 0.8]
            # B4 (P11): A/B 权重变体 —— 按 query 稳定 hash 二分。
            # A = 嵌入器类型基线权重; B = 均权对照, 离线对比两组召回质量。
            import hashlib as _hl

            variant = (
                "A"
                if int(_hl.md5(query.encode("utf-8")).hexdigest()[:8], 16) % 2 == 0
                else "B"
            )
            if variant == "A":
                weights = list(base_weights)
            else:
                mid = (base_weights[0] + base_weights[1]) / 2
                weights = [mid, mid]
            fused = reciprocal_rank_fusion(
                [keyword_items, vector_items],
                weights=weights,
                k=60,
            )
        # P1 作用域轴：其他项目的 project 记忆对当前会话不可见
        # （keyword 路径在存储层已按 session 过滤，这里是统一防线）
        fused = [
            item for item in fused
            if memory_scope.is_row_visible(item, current_project_key, current_agent_id=agent_id)
        ]

        # P4 四因子重排：RRF 只回答"像不像"。composite_score 在此基础上
        # 叠加时近性、重要性与可信度，让陈旧低可信的字面命中不再压过
        # 更新、更可信的语义次优事实。
        # M1 v2：缺省按 final_score（相关性主导 + 乘性微调）排序。
        fused = rank_by_composite(fused)

        # M2 时间双维：查询命中高置信时间词（去年/上个月/2023年/最近一周…）
        # 时，按 occurred_at 做时间窗重排——窗内命中按相关性选 + 时间桶铺开 +
        # 时间邻近度乘性 boost（±10%）；无 occurred_at / 窗外的命中降级为
        # 兜底排在窗内之后（不丢弃——存量记忆 occurred_at 全为 NULL）。
        try:
            from backend.memory.temporal_query import (
                parse_temporal_window,
                spread_by_buckets,
                temporal_boost,
            )

            temporal_window = parse_temporal_window(query)
        except Exception as exc:  # noqa: BLE001 — 时间解析失败不阻塞主路
            logger.debug("[temporal] 查询时间解析失败: %s", exc)
            temporal_window = None
        if temporal_window is not None:
            in_window: List[dict] = []
            outside: List[dict] = []
            for item in fused:
                occurred_at = item.get("occurred_at")
                if occurred_at is not None and temporal_window.contains(occurred_at):
                    boost = temporal_boost(occurred_at, temporal_window)
                    for key in ("final_score", "composite_score"):
                        if item.get(key) is not None:
                            item[key] = float(item[key]) * boost
                    in_window.append(item)
                else:
                    outside.append(item)
            in_window.sort(key=_temporal_sort_key, reverse=True)
            fused = spread_by_buckets(in_window, temporal_window) + outside

        # Phase 2: tag_graph 第三路召回（扩展已融合的候选集）
        # 策略：post-process —— 从 query 提取标签，查图谱关联记忆，
        # 合并到 fused 末尾（不破坏 RRF 排序），boost 分数弱于 RRF。
        tag_graph_items: List[dict] = []
        query_tags = _extract_query_tags(query)
        if query_tags:
            try:
                from backend.memory.tag_graph import get_tag_graph

                graph = get_tag_graph()
                if graph.total_memories > 0:  # 图谱已构建
                    graph_hits = graph.query(query_tags, top_k=5, min_cooccurrence=2)
                    existing_ids = {item.get("id") for item in fused}
                    for hit in graph_hits:
                        mem_id = hit["memory_id"]
                        if mem_id in existing_ids:
                            continue  # 已在 fused 中，不重复
                        mem = self.memory_manager.episodic.get_by_id(mem_id)
                        if mem is None:
                            mem = self.memory_manager.semantic.get_by_id(mem_id)
                        if mem is not None and memory_scope.is_row_visible(
                            mem, current_project_key, current_agent_id=agent_id
                        ):
                            # boost 分数 * 0.1（弱于 RRF 分数，避免压过主路）
                            mem["rrf_score"] = hit["score"] * 0.1
                            mem["_tag_graph_boosted"] = True
                            tag_graph_items.append(mem)
                    if tag_graph_items:
                        fused.extend(tag_graph_items)
            except Exception as exc:  # noqa: BLE001 — 图谱扩展失败不阻塞主路
                logger.debug("[tag_graph] 扩展召回失败: %s", exc)

        # M4 实体图谱召回（第四路）：query 命中实体名 → 链接记忆按
        # tanh(共享实体数×0.5) 打分扩展，弱权重追加（同 tag_graph 策略）。
        try:
            entity_graph = self._get_entity_graph_store()
            if entity_graph is not None:
                existing_ids = {item.get("id") for item in fused}
                for hit in entity_graph.query_memories(query, limit=5):
                    mem_id = hit["memory_id"]
                    if mem_id in existing_ids:
                        continue
                    mem = self.memory_manager.episodic.get_by_id(mem_id)
                    if mem is None:
                        mem = self.memory_manager.semantic.get_by_id(mem_id)
                    if mem is not None and memory_scope.is_row_visible(
                        mem, current_project_key, current_agent_id=agent_id
                    ):
                        mem["rrf_score"] = hit["score"] * 0.1
                        mem["_entity_graph_boosted"] = True
                        fused.append(mem)
        except Exception as exc:  # noqa: BLE001 — 实体图扩展失败不阻塞主路
            logger.debug("[entity_graph] 扩展召回失败: %s", exc)

        # 4. 分层：用户画像 + 项目画像（P2，始终注入）+ 高重要性 → core，
        # 其余 → episodic/semantic
        # 优化: 动态 core 槽位预算 —— 检索命中多时放宽
        _CORE_PROFILE_LIMIT = 3
        _CORE_PROJECT_LIMIT = 2
        # 动态调整：检索命中多时放宽
        if len(fused) >= 5:
            _CORE_RETRIEVED_LIMIT = 3
        elif len(fused) >= 2:
            _CORE_RETRIEVED_LIMIT = 2
        else:
            _CORE_RETRIEVED_LIMIT = 1
        core_profile: List[dict] = []
        core_project: List[dict] = []
        core_retrieved: List[dict] = []
        episodic: List[dict] = []
        semantic: List[dict] = []
        # 4.1 持久用户画像（USER.md 概念）——冻结快照条目（char 受限），
        #     不依赖本轮检索命中（hermes 冻结快照语义）。
        #     有 session_id 时取该会话的冻结切面：新会话首轮即见最新画像，
        #     已开会话保持启动时刻的切面（保 prefix cache）。
        if self.user_profile is not None:
            profile_store = (
                self.user_profile.get_snapshot_for(session_id)
                if session_id
                else self.user_profile
            )
            core_profile = profile_store.get_core_items()
        # 4.1b 项目画像（P2）：仅当会话绑定了工作区（current_project_key
        #      非空）时取该项目的冻结快照；未绑定恒为空。
        if current_project_key:
            try:
                from backend.memory.project_profile import get_project_profile

                core_project = get_project_profile().get_core_items(current_project_key)
            except Exception as exc:  # noqa: BLE001 - best-effort 注入
                logger.debug(f"项目画像 core 注入失败: {exc}")
        # 4.2 检索命中中的高重要性事实补入 core（独立预算）
        # M1 遗留修正（相关性主导）：core 层在注入与评测顺序上先于
        # episodic/semantic，importance≥8 的无条件硬提升会把排序靠后的命中
        # 抬到相关性第一名之前（golden set 高重要干扰项曾被迫 importance<8）。
        # v2 下改为「相关性前缀门控」：只有融合排序头部连续的高重要命中
        # （从第一名起、中间不隔任何低重要命中）才可提升进 core —— 提升
        # 永不改变相关性顺序；其余高重要命中留在原层按 final_score 排
        # （importance 已以 ±10% 乘性微调进入 final_score）。
        # legacy（SAGE_MEMORY_RANK_V2=0）保持旧行为：任意位置提升。
        v2_rank = rank_v2_enabled()
        promoting = True
        for item in fused[: limit * 2]:
            importance = item.get("importance", 5)
            if importance >= 8 and (promoting or not v2_rank):
                core_retrieved.append(item)
            else:
                if v2_rank:
                    promoting = False
                if item.get("memory_type") == "semantic" or item.get("category") == "fact":
                    semantic.append(item)
                else:
                    episodic.append(item)

        core = (
            core_profile[:_CORE_PROFILE_LIMIT]
            + core_project[:_CORE_PROJECT_LIMIT]
            + core_retrieved[:_CORE_RETRIEVED_LIMIT]
        )

        logger.info(
            "[retrieval] embedder=%s is_semantic=%s variant=%s weights=%s "
            "keyword_hits=%s vector_hits=%s tag_graph_hits=%s fused=%s core=%s session_id=%s",
            type(self.embedder).__name__,
            getattr(self.embedder, "is_semantic", False),
            variant,
            weights,
            len(keyword_items),
            len(vector_items),
            len(tag_graph_items),
            len(fused),
            len(core),
            session_id[:8] if session_id else None,
        )

        # Phase 2: recall_eval 在线日志（无 feedback 信号时仅记录检索事件）
        # P0-3: 同时把 variant / weights 落库 —— 让这个早已存在、却从未被
        # 分别度量过的 A/B 权重实验第一次可比较。
        try:
            from backend.memory.recall_eval import get_recall_evaluator

            recall_db = self._recall_db()
            evaluator = get_recall_evaluator(db=recall_db)
            all_results = (
                list(core[: _CORE_PROFILE_LIMIT + _CORE_PROJECT_LIMIT + _CORE_RETRIEVED_LIMIT])
                + list(episodic[:limit])
                + list(semantic[:limit])
            )
            evaluator.log_retrieval(
                query=query,
                results=all_results,
                session_id=session_id,
                variant=variant,
                weights=weights,
                db=recall_db,
            )
        except Exception as exc:  # noqa: BLE001 — 日志失败不阻塞返回
            logger.debug("[recall_eval] 日志记录失败: %s", exc)

        # M3 观察层检索：证据支撑的信念（独立于事实层，进 MemoryContext.observations）
        observations: List[dict] = []
        obs_store = self._get_observation_store()
        if obs_store is not None:
            try:
                from backend.memory.observation import is_stale

                # 多取候选（limit*4，agent 下推）再过滤——避免别的项目/专家
                # 观察占满 top-N 导致当前会话召回饥饿
                for hit in obs_store.search(
                    query, limit=limit * 4, agent_id=agent_id
                ):
                    if not memory_scope.is_row_visible(
                        hit, current_project_key, current_agent_id=agent_id
                    ):
                        continue
                    hit["stale"] = is_stale(hit)
                    observations.append(hit)
                    if len(observations) >= limit:
                        break
                observations = observations[:limit]
            except Exception as exc:  # noqa: BLE001 — 观察层检索失败不阻塞主路
                logger.debug("[observation] 检索失败: %s", exc)
        # M4 预写答案页：会话绑定工作区时注入项目常驻问题页（读 DB、无检索
        # 无 LLM；进 observations 渲染【综合观察】，带来源观察数证据徽章）
        if current_project_key:
            try:
                pages_store = self._get_pages_store()
                if pages_store is not None:
                    for page in pages_store.list_for_project(
                        current_project_key, limit=3
                    ):
                        observations.append(
                            {
                                "id": page["id"],
                                "content": page.get("content", ""),
                                "title": page.get("name"),
                                "proof_count": len(
                                    page.get("source_observation_ids") or []
                                ),
                                "stale": False,
                                "kind": "page",
                                "scope": "project",
                            }
                        )
            except Exception as exc:  # noqa: BLE001 — 页面注入失败不阻塞主路
                logger.debug("[pages] 注入失败: %s", exc)

        # M3 prefer_observations（SAGE_PREFER_OBSERVATIONS=1，缺省关）：返回
        # observation 时抑制其证据来源原始事实的重复命中（信念+原文不双份注入）
        if observations and _prefer_observations_enabled():
            suppressed = {
                str(mid)
                for obs in observations
                if obs.get("kind") != "page"
                for mid in (obs.get("source_memory_ids") or [])
            }
            if suppressed:
                episodic = [
                    it for it in episodic if str(it.get("id")) not in suppressed
                ]
                semantic = [
                    it for it in semantic if str(it.get("id")) not in suppressed
                ]
                core = [it for it in core if str(it.get("id")) not in suppressed]

        return MemoryContext(
            working=keyword_results.get("working", []),
            episodic=episodic[:limit],
            semantic=semantic[:limit],
            core=core[: _CORE_PROFILE_LIMIT + _CORE_PROJECT_LIMIT + _CORE_RETRIEVED_LIMIT],
            observations=observations,
        )

    async def store(
        self,
        content: str,
        session_id: str,
        importance: int = 5,
        tags: Optional[List[str]] = None,
        source_turn_id: Optional[str] = None,
        source_message_id: Optional[str] = None,
        memory_category: Optional[str] = None,
        agent_id: Optional[str] = None,
        title: Optional[str] = None,
        occurred_at: Optional[int] = None,
        occurred_precision: Optional[str] = None,
        perspective: Optional[str] = None,
        entities: Optional[List[str]] = None,
        caused_by: Optional[str] = None,
    ) -> str:
        """存储记忆

        调用 MemoryManager.memorize() 存储记忆到合适的记忆层。
        同时将记忆内容向量化存入 VectorStore，供后续向量检索使用。
        写入前进行安全扫描（Hermes 风格），阻止可疑内容。

        Args:
            content: 要存储的记忆内容
            session_id: 关联的会话 ID
            importance: 重要性评分 (1-10),默认 5
            tags: 可选的标签列表,用于分类和检索
            source_turn_id: 该事实来源的 turn ID（Task 4 / Gap A 可追溯性）
            source_message_id: 该事实来源的 message ID（Task 4 / Gap A）
            memory_category: 事实分类（user_pref / project_fact / task_summary /
                cross_session_pattern — 由调用方/extractor 决定）
            agent_id: M3-Task 4 新增；写入归该专家的私有层。
                None = 共享层；'primary' = 默认助手私有；'specialist-x' = 专家私有。

        Returns:
            str: 生成的记忆 ID。episodic/semantic 为持久 ID;
            工作记忆为合成 ID ``wm:<session>:<seq>``;memorize 返回 None 时返回空字符串
        """
        from backend.memory.safety import get_scanner

        logger.debug(f"Storing memory: {content[:50]}...")

        # 安全扫描（Hermes 风格）
        scan_result = get_scanner().scan_write(content)
        if scan_result.blocked:
            logger.warning(
                f"Memory write blocked: {scan_result.reason} "
                f"(threat_level={scan_result.threat_level})"
            )
            return ""

        # 统一分类（与 MemoryManager 共用模块级 classify_memory_type,消除规则漂移）
        memory_type = classify_memory_type("auto", importance, content)

        # 构建元数据（含 win7 Task 4 / Gap A 可追溯性字段，经 MemoryManager →
        # EpisodicMemory 链写入 source_turn_id / source_message_id / memory_category 列）
        metadata = {
            "session_id": session_id,
            "tags": tags or [],
            "source_turn_id": source_turn_id,
            "source_message_id": source_message_id,
            "memory_category": memory_category,
            "title": title,
        }

        # P3 (Mem0 风格): 写入前冲突消解——NOOP 复用既有记忆 ID,
        # UPDATE 写新行并使旧行失效;返回 None 表示按 ADD 走原路径。
        # 消解的任何失败都不阻塞写入（退回普通 append）。
        conflict_id = await self._resolve_conflict(
            content,
            session_id,
            importance,
            metadata,
            memory_type,
            occurred_at=occurred_at,
            occurred_precision=occurred_precision,
            perspective=perspective,
        )
        if conflict_id is not None:
            self._link_entities(conflict_id, memory_type, entities)
            self._link_causal(conflict_id, caused_by)
            return conflict_id

        # 调用 MemoryManager.memorize() 存储记忆（透传分类结果与会话 ID）
        # Phase 2 fix: 同时传 tags= 顶层参数 —— episodic 从 metadata["tags"] 读，
        # semantic 从 tags= 读。此前只走 metadata 导致 semantic 记忆丢失 tags。
        # M2/M3：occurred_* / perspective 仅在显式给出时透传（保旧调用形态）
        extra_kwargs = {}
        if occurred_at is not None or occurred_precision is not None:
            extra_kwargs["occurred_at"] = occurred_at
            extra_kwargs["occurred_precision"] = occurred_precision
        if perspective is not None:
            extra_kwargs["perspective"] = perspective
        memory_id = self.memory_manager.memorize(
            content=content,
            memory_type=memory_type,
            importance=importance,
            tags=tags,
            metadata=metadata,
            session_id=session_id,
            agent_id=agent_id,
            title=title,
            **extra_kwargs,
        )

        # 向量化存储（仅持久层记忆:工作记忆合成 id 不入向量库）
        # Round 1: 同 retrieve(), encode 含 HTTP/ONNX 推理, 挪线程执行器
        # (T2 的队列化由该方案覆盖 —— run_in_executor 同样不阻塞事件循环)。
        await self._vector_add(memory_id, content, memory_type, session_id)

        # M4 实体图谱：实体名链接到记忆（增量维护，不再重启重建）
        self._link_entities(memory_id, memory_type, entities)
        # M4 因果边（caused_by 短语 → recall 解析 → memory_links，best-effort）
        self._link_causal(memory_id, caused_by)

<<<<<<< HEAD
=======
        await self._notify_evolution_trigger(memory_id, None, session_id)

>>>>>>> origin/main
        return memory_id or ""

    # ---- P3 冲突消解 -------------------------------------------------------

    async def _resolve_conflict(
        self,
        content: str,
        session_id: str,
        importance: int,
        metadata: dict,
        memory_type: str,
        occurred_at: Optional[int] = None,
        occurred_precision: Optional[str] = None,
        perspective: Optional[str] = None,
    ) -> Optional[str]:
        """写入前冲突消解（判定 + 落库委托 manager,单一事实来源）。

        Returns:
            非 None 表示本条写入已被消解处理,调用方直接返回该值作为记忆 ID
            （NOOP → 既有 ID, 不重复入向量库; UPDATE/ADD → 新行 ID, 向量
            写入在此完成）。None → 不适用/失败, 调用方走原 ADD 路径。
        """
        if memory_type not in ("episodic", "semantic"):
            return None
        # 类级结构探测: Mock manager 不会误判为"已实现"（同 store_profile 模式）
        mm = self.memory_manager
        if not hasattr(type(mm), "memorize_with_conflict_check"):
            return None

        from backend.memory.conflict import OP_NOOP

        extra_kwargs = {}
        if occurred_at is not None or occurred_precision is not None:
            extra_kwargs["occurred_at"] = occurred_at
            extra_kwargs["occurred_precision"] = occurred_precision
        if perspective is not None:
            extra_kwargs["perspective"] = perspective

        try:
<<<<<<< HEAD
            # 冲突消解内部可能走语义嵌入（ONNX 推理 / HTTP embedding 端点），
            # 属阻塞调用 —— 必须在执行器里跑，否则 SAGE_EMBEDDER=model 时
            # 一次写入会把事件循环卡满 HTTP 超时（默认 10s）。
            loop = asyncio.get_running_loop()
            memory_id, op = await loop.run_in_executor(
                None,
                lambda: mm.memorize_with_conflict_check(
                    content=content,
                    memory_type=memory_type,
                    importance=importance,
                    metadata=metadata,
                    session_id=session_id,
                    **extra_kwargs,
                ),
=======
            memory_id, op = mm.memorize_with_conflict_check(
                content=content,
                memory_type=memory_type,
                importance=importance,
                metadata=metadata,
                session_id=session_id,
                **extra_kwargs,
>>>>>>> origin/main
            )
        except Exception as exc:  # noqa: BLE001 — 消解失败不阻塞写入
            logger.warning(f"冲突消解失败, 退回直接写入: {exc}")
            return None

        # NOOP 复用既有行——其向量早已入库（若有),不重复写
        if op != OP_NOOP:
            await self._vector_add(memory_id, content, memory_type, session_id)
        await self._notify_evolution_trigger(memory_id, op, session_id)
        return memory_id

    async def _notify_evolution_trigger(
        self,
        memory_id: Optional[str],
        conflict_op: Optional[str],
        session_id: str,
    ) -> None:
        """记忆写入后通知事件驱动进化触发器（best-effort，绝不抛异常）。

        每条持久化事实都计入写入阈值；冲突消解返回 ``add`` 时额外触发
        即时反思。触发器未装配 scheduler 时为静默 no-op。
        """
        try:
            from backend.scheduler.evolution_trigger import notify_memory_write
        except Exception:  # noqa: BLE001 — 触发器模块缺失 → 静默 no-op
            return
        try:
            await notify_memory_write(
                self.memory_manager, memory_id or "", conflict_op, session_id
            )
        except Exception:  # noqa: BLE001 — trigger 失败不打断主流程
            logger.debug("evolution trigger failed", exc_info=True)

    async def _vector_add(
        self,
        memory_id: Optional[str],
        content: str,
        memory_type: str,
        session_id: str,
    ) -> None:
        """持久层记忆入向量库（best-effort,工作记忆/空 ID 跳过）。"""
        if (
            self.vector_store is None
            or not memory_id
            or memory_type not in ("episodic", "semantic")
        ):
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            lambda: self.vector_store.add(
                memory_id, content, memory_type=memory_type, session_id=session_id
            ),
        )

    async def store_profile(
        self,
        content: str,
        category: str = "preference",
        importance: int = 5,
        session_id: Optional[str] = None,
    ) -> str:
        """存储用户画像（USER.md 概念, MemoryPort 协议外的扩展方法）。

        把"关于用户的知识"写入持久画像库, 而非通用三层记忆。
        ``extract_and_store_memory`` 通过结构性探测（``getattr``）调用本方法;
        未实现时自动降级到 ``store()``（向后兼容）。

        画像库**不可用**（init 失败）时也降级到 ``store()``——偏好事实
        不因画像库故障而丢失（review MEDIUM）。

        Args:
            content: 画像内容（一句话）。
            category: 类别, 见 ``UserProfileStore.VALID_CATEGORIES``。
            importance: 重要性 1-10。
            session_id: 可选会话 ID（降级到 store() 时透传）。

        Returns:
            画像 ID；写入被跳过（重复/安全拦截）时返回空串；
            画像库不可用降级到 store() 时返回通用记忆 ID。
        """
        if self.user_profile is None:
            logger.warning("UserProfileStore 不可用, 降级到通用记忆 store()")
            return await self.store(
                content=content,
                session_id=session_id or "",
                importance=importance,
                tags=[category],
            )
        try:
            pid = self.user_profile.upsert(
                content,
                category=category,
                importance=importance,
                source="per_turn",
                evidence_session_id=session_id,
            )
            return pid or ""
        except Exception as exc:  # noqa: BLE001 - best-effort 契约
            logger.warning(f"User profile store failed: {exc}")
            return await self.store(
                content=content,
                session_id=session_id or "",
                importance=importance,
                tags=[category],
            )

    def recent_fact_contents(self, limit: int = 20) -> List[str]:
        """近期 episodic+semantic 记忆与用户画像内容列表（供提取器去重）。

        best-effort：任何失败返回空列表，不影响记忆写入主流程。
        """
        contents: List[str] = []
        try:
<<<<<<< HEAD
            # 自动抽取的 preference/goal/environment 会写入 user_profile，
            # 不在这两个表里；不带上画像内容时提取器会把同一偏好每轮重抽。
=======
            # 先取画像并为其保留名额，避免 episodic/semantic 占满 limit
            # 后画像内容被尾部截断（画像正是自动抽取偏好/目标的主落点）。
>>>>>>> origin/main
            profile_contents: List[str] = []
            if self.user_profile is not None:
                profile_cap = max(1, min(limit // 2, max(2, limit // 4)))
                for entry in self.user_profile.list() or []:
                    text = str(entry.get("content") or "").strip()
                    if text:
                        profile_contents.append(text[:100])
                        if len(profile_contents) >= profile_cap:
                            break
            half = max(1, (limit - len(profile_contents)) // 2)
            for store in (self.memory_manager.episodic, self.memory_manager.semantic):
                for mem in store.get_recent(limit=half) or []:
                    text = (mem.get("summary") or mem.get("content") or "").strip()
                    if text:
                        contents.append(text[:100])
<<<<<<< HEAD
=======
            # 自动抽取的 preference/goal/environment 会写入 user_profile，
            # 不在这两个表里；不带上画像内容时提取器会把同一偏好每轮重抽。
>>>>>>> origin/main
            contents.extend(profile_contents)
        except Exception as exc:  # noqa: BLE001 — 去重提示失败可容忍
            logger.debug(f"读取近期记忆内容失败(existing_facts 降级为空): {exc}")
        return contents[:limit]

    def count_auto_memories_since(self, session_id: str, since_ms: int) -> int:
        """统计会话自 ``since_ms`` 起的**自动**记忆写入数（日配额用）。

        覆盖两条自动写入路径，且排除用户手工写入：
        - ``memories_episodic``：source='auto'（手工 save_memory 写 'manual'）；
        - ``user_profile``：source='per_turn'（per-turn 抽取的偏好/目标/环境）。
        """
        try:
            conn = self.memory_manager.episodic.db.get_connection()
            episodic = conn.execute(
                "SELECT COUNT(*) FROM memories_episodic"
                " WHERE session_id = ? AND created_at >= ? AND source = 'auto'",
                (session_id, int(since_ms)),
            ).fetchone()[0] or 0
            profile = conn.execute(
                "SELECT COUNT(*) FROM user_profile"
                " WHERE evidence_session_id = ? AND created_at >= ?"
                " AND source = 'per_turn'",
                (session_id, int(since_ms)),
            ).fetchone()[0] or 0
            return int(episodic) + int(profile)
        except Exception as exc:  # noqa: BLE001 — 配额查询失败按 0 处理
            logger.debug(f"count_auto_memories_since 查询失败: {exc}")
            return 0

    async def compress(self, session_id: str) -> None:
        """压缩工作记忆

        当工作记忆的 Token 数量超过阈值(3000)时,调用 ConsolidationPipeline
        将其压缩为摘要,并存储到情景记忆中。

        Args:
            session_id: 会话 ID,用于关联压缩后的记忆

        Returns:
            None

        Note:
            此方法通常由 ChatService 在每次对话后自动调用。
            如果该会话 Token 数量未超过阈值,则不执行任何操作。
        """
        # 检查指定会话工作记忆的 Token 数量（按 session 隔离）
        session_tokens = self.memory_manager.working.total_tokens_for(session_id)
        if session_tokens > 3000:
            logger.info(f"Compressing working memory for session: {session_id}")

            # 调用 ConsolidationPipeline.consolidate() 压缩记忆
            # consolidate() 会:
            # 1. 获取该会话工作记忆中的所有消息
            # 2. 使用 LLM 或简单策略生成摘要
            # 3. 将摘要存储到情景记忆
            # 4. 清空该会话的工作记忆
            self.consolidation.consolidate(self.memory_manager, session_id=session_id)
        else:
            logger.debug(f"Skipping compression: tokens={session_tokens} <= 3000")

    # ------------------------------------------------------------------ #
    # Task 5 / Gap E — traceability queries (by-turn / category / session)
    # ------------------------------------------------------------------ #
    # The underlying EpisodicMemory methods are synchronous SQLite calls;
    # they run in a worker thread via asyncio.to_thread so the event loop
    # stays responsive (consistent with commit a7baaf98's offload policy).

    async def find_by_turn(
        self, turn_id: str, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """返回 source_turn_id == turn_id 的所有记忆（最新在前）。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            functools.partial(
                self.memory_manager.episodic.find_by_turn, turn_id, limit=limit
            ),
        )

    async def find_by_category(
        self, category: str, *, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """返回按 memory_category 过滤的记忆（最新在前）。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            functools.partial(
                self.memory_manager.episodic.find_by_category,
                category,
                limit=limit,
            ),
        )

    async def find_by_category_and_session(
        self, category: str, session_id: str, *, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """返回按 category AND session_id 过滤的记忆（最新在前）。"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            functools.partial(
                self.memory_manager.episodic.find_by_category_and_session,
                category,
                session_id,
                limit=limit,
            ),
        )
