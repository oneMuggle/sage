"""M1 离线召回评测 runner —— golden set 对照基线。

把 ``golden_set.json`` 的合成记忆种进临时 SQLite 库，装配
``MemoryManager`` + ``MemoryAdapter``（显式注入 HashEmbedder，走确定性
的关键词检索路径），分别以两种排序公式跑 ``RecallEvaluator.evaluate_offline``
（precision / recall@k / MRR / nDCG）：

- ``v2``     ：乘性排序（缺省，``SAGE_MEMORY_RANK_V2=1``，相关性主导）；
- ``legacy`` ：旧加性四因子（``SAGE_MEMORY_RANK_V2=0``）。

任何排序/阈值/嵌入改动都应先跑这份对照，贴新旧指标再合入。

用法::

    python -m backend.memory.eval.recall_benchmark          # 打印对照表
    python -m backend.memory.eval.recall_benchmark --json   # 输出 JSON
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

GOLDEN_SET_PATH = Path(__file__).with_name("golden_set.json")

#: 评测固定会话 ID（与原会话软过滤无关——夹具不绑定会话）
_EVAL_SESSION_ID = "golden-eval-session"

#: 评测 K 值
_K_VALUES = [1, 3, 5]


def load_golden_set(path: Optional[Any] = None) -> Dict[str, Any]:
    """载入 golden set 夹具（缺省读同目录 golden_set.json）。"""
    target = Path(path) if path else GOLDEN_SET_PATH
    with open(target, encoding="utf-8") as fh:
        return json.load(fh)


def _build_adapter(tmp_dir: str):
    """临时库 + MemoryManager + MemoryAdapter（HashEmbedder 确定性注入）。"""
    from backend.adapters.out.memory.adapter import MemoryAdapter
    from backend.data.database import Database
    from backend.memory.embedder import HashEmbedder
    from backend.memory.episodic import EpisodicMemory
    from backend.memory.manager import MemoryManager
    from backend.memory.semantic import SemanticMemory
    from backend.memory.working import WorkingMemory

    db = Database(db_path=os.path.join(tmp_dir, "golden.db"))
    db.init_db()
    manager = MemoryManager(
        working=WorkingMemory(max_size=10, max_tokens=2000),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )
    adapter = MemoryAdapter(manager, embedder=HashEmbedder(dimensions=256))
    return db, manager, adapter


def _seed_fixtures(
    db: Any, manager: Any, memories: List[Dict[str, Any]]
) -> Dict[str, str]:
    """写入夹具记忆并按 ``age_days`` 回写 created_at/accessed_at。

    Returns:
        key → 实际写入的记忆 ID
    """
    now_ms = int(time.time() * 1000)
    conn = db.get_connection()
    ids: Dict[str, str] = {}
    for mem in memories:
        mid = manager.memorize(
            content=mem["content"],
            memory_type=mem.get("type", "episodic"),
            importance=int(mem.get("importance", 5)),
            scope=mem.get("scope", "user"),
        )
        if not mid:
            raise RuntimeError(f"golden 夹具写入失败: {mem.get('key')}")
        ids[mem["key"]] = mid
        ts = now_ms - int(float(mem.get("age_days", 0)) * 86_400_000)
        if mem.get("type", "episodic") == "semantic":
            conn.execute(
                "UPDATE memories_semantic SET created_at = ? WHERE id = ?",
                (ts, mid),
            )
        else:
            conn.execute(
                "UPDATE memories_episodic SET created_at = ?, accessed_at = ?, "
                "source = COALESCE(?, source) WHERE id = ?",
                (ts, ts, mem.get("source"), mid),
            )
    conn.commit()
    return ids


def _evaluate(
    adapter: Any, golden: Dict[str, Any], ids: Dict[str, str]
) -> Dict[str, float]:
    """对 golden queries 跑 evaluate_offline，返回平均指标。"""
    from backend.memory.recall_eval import RecallEvaluator

    queries = []
    for q in golden["queries"]:
        relevant_ids = [ids[key] for key in q["relevant"] if key in ids]
        if not relevant_ids:
            continue
        queries.append(
            {
                "query": q["query"],
                "relevant_ids": relevant_ids,
                "session_id": _EVAL_SESSION_ID,
            }
        )
    evaluator = RecallEvaluator()
    return evaluator.evaluate_offline(
        queries=queries, retrieve_fn=adapter.retrieve, k_values=_K_VALUES
    )


def run_golden_benchmark(path: Optional[Any] = None) -> Dict[str, Dict[str, float]]:
    """跑 v2 与 legacy 两种排序的对照，返回 ``{"v2": metrics, "legacy": metrics}``。"""
    golden = load_golden_set(path)
    results: Dict[str, Dict[str, float]] = {}
    prev_flag = os.environ.get("SAGE_MEMORY_RANK_V2")
    try:
        for mode, flag_value in (("v2", "1"), ("legacy", "0")):
            os.environ["SAGE_MEMORY_RANK_V2"] = flag_value
            with tempfile.TemporaryDirectory(prefix="sage-mem-golden-") as tmp:
                db, manager, adapter = _build_adapter(tmp)
                ids = _seed_fixtures(db, manager, golden["memories"])
                results[mode] = _evaluate(adapter, golden, ids)
    finally:
        if prev_flag is None:
            os.environ.pop("SAGE_MEMORY_RANK_V2", None)
        else:
            os.environ["SAGE_MEMORY_RANK_V2"] = prev_flag
    return results


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    results = run_golden_benchmark()
    if "--json" in argv:
        print(json.dumps(results, ensure_ascii=False, indent=2))  # noqa: T201
        return 0
    keys = sorted(results["v2"])
    print(f"{'metric':<16}{'v2':>10}{'legacy':>10}")  # noqa: T201
    for key in keys:
        v2 = results["v2"].get(key, 0.0)
        legacy = results["legacy"].get(key, 0.0)
        print(f"{key:<16}{v2:>10.4f}{legacy:>10.4f}")  # noqa: T201
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
