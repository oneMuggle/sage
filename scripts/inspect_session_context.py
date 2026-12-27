#!/usr/bin/env python3
"""按会话 ID 排查上下文管理（压缩）情况 —— 只读诊断脚本。

用途
----
怀疑"过早压缩 / 压缩策略太激进"时，给定一个会话 id（或 id 前缀 / --current），
打印该会话上下文管理的全链路证据（全部只读，不写库）：

1. 会话元信息 + 压缩归档（session_lineage）
2. compaction_events 表 —— 每次压缩尝试的无内容遥测（kind/trigger/outcome/
   tokens_before→tokens_after/layers/layer_savings/duration）。迁移 v28/v34
   （2026-12-13）起才有数据，更早的会话此表为空
3. session_events(type=compaction.performed) —— 被折叠消息 ids + 续接消息
4. messages.compact_info / compacted_at —— 续接摘要行（before/after/removed
   与摘要正文）+ 被标记的前缀行数
5. usage_events 时间线 —— 每轮请求的 prompt_tokens 与 context_breakdown
   分类构成，自动标注疑似压缩掉点（prompt 骤降）
6. 当前配置下生效的压缩阈值复算（app_settings 的 maxContext/autoContext +
   模型目录窗口 + SAGE_COMPACT_THRESHOLD / preferences.compact_threshold_tokens）
7. 后端日志里该会话的压缩相关行（data/logs/sage_YYYYMMDD.log）

用法（用 sage-backend 环境的解释器）::

    /home/fz/anaconda3/envs/sage-backend/bin/python \\
        scripts/inspect_session_context.py --current
    ... scripts/inspect_session_context.py <session_id 或前缀>
    ... scripts/inspect_session_context.py --list

DB 解析顺序：--db > 环境变量 SAGE_DB_PATH > <repo>/data/sage.db
（dev 模式 Electron，当前运行中的桌面端） > ~/.config/sage/sage.db（packaged）。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.chat.context_budget_model import (  # noqa: E402 — 仅 stdlib 依赖
    derive_compact_threshold,
    resolve_history_budget,
    resolve_retain_tokens,
)
from backend.model_catalog.context import (  # noqa: E402
    effective_window,
    model_context_window,
    sanitize_manual_window,
)
from backend.model_catalog.schemas import ContextLimits  # noqa: E402

# backend/chat/compaction.py:MIN_COMPACT_MESSAGE_COUNT（消息数地板，保护短对话）
MIN_COMPACT_MESSAGE_COUNT = 12

#: LLMConfig.max_tokens 默认值（backend/core/legacy/llm_client.py）——压缩阈值
#: 的 max_output 预留口径
DEFAULT_MAX_OUTPUT_TOKENS = 4096


def _hr(title: str = "") -> None:
    print()
    if title:
        print(f"== {title} ==")
    else:
        print("=" * 78)


def _ts(ms: Optional[int]) -> str:
    if not ms:
        return "-"
    return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_tok(n: Optional[int]) -> str:
    if n is None:
        return "-"
    n = int(n)
    if abs(n) >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def resolve_db_path(explicit: Optional[str]) -> Path:
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("SAGE_DB_PATH"):
        candidates.append(Path(os.environ["SAGE_DB_PATH"]))
    candidates.append(REPO_ROOT / "data" / "sage.db")
    candidates.append(Path.home() / ".config" / "sage" / "sage.db")
    for path in candidates:
        if path.exists():
            return path
    raise SystemExit(
        "找不到 sage.db，候选: " + ", ".join(str(p) for p in candidates)
    )


def resolve_logs_dir(db_path: Path) -> Optional[Path]:
    """日志目录：优先 DB 同级的 logs/（dev=repo/data/logs，packaged=userData/logs），
    回退 backend/logs。"""
    for cand in (db_path.parent / "logs", REPO_ROOT / "backend" / "logs"):
        if cand.is_dir():
            return cand
    return None


def open_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def find_session(conn: sqlite3.Connection, session_id: str) -> Dict[str, Any]:
    """支持完整 id 或前缀匹配（唯一命中才返回）。"""
    row = conn.execute(
        "SELECT * FROM sessions WHERE id = ?", (session_id,)
    ).fetchone()
    if row is None:
        rows = conn.execute(
            "SELECT * FROM sessions WHERE id LIKE ? ORDER BY updated_at DESC LIMIT 6",
            (session_id + "%",),
        ).fetchall()
        if not rows:
            raise SystemExit(f"找不到会话: {session_id}")
        if len(rows) > 1:
            print(f"前缀 {session_id!r} 命中多个会话:")
            for r in rows:
                print(f"  {r['id']}  {_ts(r['updated_at'])}  {r['title']}")
            raise SystemExit("请给更长的前缀或完整 id")
        row = rows[0]
    return dict(row)


def _pref(conn: sqlite3.Connection, key: str) -> Optional[str]:
    try:
        row = conn.execute(
            "SELECT value FROM preferences WHERE key = ?", (key,)
        ).fetchone()
    except sqlite3.Error:
        return None
    return None if row is None else row[0]


def _app_settings(conn: sqlite3.Connection) -> Dict[str, Any]:
    raw = _pref(conn, "app_settings")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _parse_positive_int(raw: Any) -> Optional[int]:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


# ---------------------------------------------------------------------------
# 各段落
# ---------------------------------------------------------------------------


def show_session_overview(conn: sqlite3.Connection, session: Dict[str, Any]) -> None:
    _hr("会话")
    sid = session["id"]
    print(f"id          : {sid}")
    print(f"title       : {session.get('title')}")
    print(f"created_at  : {_ts(session.get('created_at'))}")
    print(f"updated_at  : {_ts(session.get('updated_at'))}")
    print(
        f"message_cnt : {session.get('message_count')}  "
        f"archived={session.get('is_archived')}  "
        f"conversation_type={session.get('conversation_type')}"
    )
    if session.get("parent_id"):
        print(f"parent_id   : {session['parent_id']}（本会话是压缩归档）")

    # 压缩归档谱系
    try:
        rows = conn.execute(
            "SELECT l.child_id, l.reason, l.created_at, s.title, s.message_count "
            "FROM session_lineage l LEFT JOIN sessions s ON s.id = l.child_id "
            "WHERE l.parent_id = ? ORDER BY l.created_at ASC",
            (sid,),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    if rows:
        print(f"压缩归档({len(rows)}):")
        for r in rows:
            print(
                f"  {_ts(r['created_at'])}  {r['child_id']}  "
                f"{r['title']!r}  messages={r['message_count']}"
            )
    else:
        print("压缩归档    : 无")


def show_compaction_events(conn: sqlite3.Connection, sid: str) -> None:
    _hr("compaction_events 表（压缩遥测，v28/v34；2026-12-13 起落库）")
    if not _table_exists(conn, "compaction_events"):
        print("表不存在（迁移未跑）")
        return
    rows = conn.execute(
        "SELECT * FROM compaction_events WHERE session_id = ? "
        "ORDER BY created_at ASC",
        (sid,),
    ).fetchall()
    if not rows:
        print("无记录（迁移 v28 于 2026-12-13 上线，之前发生的压缩不会出现在这里）")
        return
    for r in rows:
        try:
            layers = json.loads(r["layers_applied"] or "[]")
        except (TypeError, ValueError):
            layers = r["layers_applied"]
        try:
            savings = json.loads(r["layer_savings"] or "{}")
        except (TypeError, ValueError):
            savings = {}
        before, after = int(r["tokens_before"] or 0), int(r["tokens_after"] or 0)
        saved = max(0, before - after)
        ratio = (saved / before * 100) if before else 0.0
        print(
            f"{_ts(r['created_at'])}  kind={r['kind']}  trigger={r['trigger_kind']}  "
            f"outcome={r['outcome']}  {_fmt_tok(before)}→{_fmt_tok(after)} "
            f"(-{_fmt_tok(saved)}, -{ratio:.0f}%)  layers={layers}  "
            f"dur={r['duration_ms']}ms"
            + (f"  failure={r['failure_class']}" if r["failure_class"] else "")
            + (f"  layer_savings={savings}" if savings else "")
        )


def show_session_events(conn: sqlite3.Connection, sid: str) -> None:
    _hr("session_events(type=compaction.performed)")
    rows = conn.execute(
        "SELECT seq, payload, created_at FROM session_events "
        "WHERE session_id = ? AND type = 'compaction.performed' "
        "ORDER BY created_at ASC",
        (sid,),
    ).fetchall()
    if not rows:
        print("无记录")
        return
    for r in rows:
        try:
            p = json.loads(r["payload"] or "{}")
        except (TypeError, ValueError):
            p = {}
        deleted = p.get("deleted_ids") or []
        print(
            f"{_ts(r['created_at'])}  seq={r['seq']}  removed={p.get('removed_count')} "
            f"deleted_ids={len(deleted)}  reason={p.get('reason')}  "
            f"continuation_id={p.get('continuation_id')}"
        )


def show_messages_compaction(conn: sqlite3.Connection, sid: str) -> None:
    _hr("messages 压缩痕迹（compact_info 续接行 / compacted_at 标记行）")
    rows = conn.execute(
        "SELECT id, role, content, compact_info, compacted_at, segment_id, created_at "
        "FROM messages WHERE session_id = ? AND compact_info IS NOT NULL "
        "ORDER BY created_at ASC",
        (sid,),
    ).fetchall()
    if rows:
        print(f"续接摘要行（{len(rows)} 条）：")
        for r in rows:
            try:
                info = json.loads(r["compact_info"] or "{}")
            except (TypeError, ValueError):
                info = {}
            head = (r["content"] or "").replace("\n", " ")[:120]
            print(
                f"  {_ts(r['created_at'])}  seg={r['segment_id']}  "
                f"before={info.get('before')} after={info.get('after')} "
                f"removed={info.get('removed')}  id={r['id']}"
            )
            print(f"    摘要开头: {head}…")
    else:
        print("无 compact_info 续接行")
    marks = conn.execute(
        "SELECT compacted_at, COUNT(*) c FROM messages "
        "WHERE session_id = ? AND compacted_at IS NOT NULL GROUP BY compacted_at "
        "ORDER BY compacted_at ASC",
        (sid,),
    ).fetchall()
    if marks:
        print("被折叠前缀行（compacted_at 分组）：")
        for m in marks:
            print(f"  {_ts(m['compacted_at'])}  rows={m['c']}")
    else:
        print("无 compacted_at 标记行")


def _parse_breakdown(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def show_usage_timeline(conn: sqlite3.Connection, sid: str, limit: int) -> None:
    _hr(
        "usage_events 时间线（每轮请求 prompt 占用；▼ = 相对上一行骤降 ≥30%，疑似压缩后）"
    )
    rows = conn.execute(
        "SELECT created_at, model, prompt_tokens, completion_tokens, cached_tokens, "
        "cache_read_tokens, cache_creation_tokens, context_breakdown "
        "FROM usage_events WHERE session_id = ? ORDER BY created_at ASC",
        (sid,),
    ).fetchall()
    if not rows:
        print("该会话没有 usage_events 记录")
        return
    if limit and len(rows) > limit:
        rows = rows[-limit:]
        print(f"…仅显示最近 {limit} 条（--usage-limit 可调）")
    header = (
        f"{'时间':<19} {'模型':<18} {'prompt':>7} {'cache':>7} "
        f"{'hist':>7} {'tools':>6} {'sys':>5} {'skill':>5} {'dyn':>5} {'cur':>6}"
    )
    print(header)
    # 同一轮里穿插着"辅助调用"（标题生成/子代理等，tools 只有 ~2k），
    # 与主请求（tools 30k+）混在一起会误报骤降 —— 只拿主请求序列（tools>=15k
    # 或无 breakdown）比较。
    prev_prompt = 0
    for r in rows:
        bd = _parse_breakdown(r["context_breakdown"])
        cats = bd.get("categories") or {}
        hist = (
            (cats.get("history_user") or 0)
            + (cats.get("history_assistant") or 0)
            + (cats.get("history_tool") or 0)
        )
        tools = cats.get("tools")
        prompt = int(r["prompt_tokens"] or 0)
        is_main = tools is None or int(tools) >= 15000
        mark = ""
        if is_main and prev_prompt > 2000 and prompt < prev_prompt * 0.7:
            mark = f"  ▼ 压缩后？（上一主请求 {_fmt_tok(prev_prompt)}）"
        print(
            f"{_ts(r['created_at']):<19} {str(r['model'] or '-'):<18} "
            f"{_fmt_tok(prompt):>7} {_fmt_tok(r['cache_read_tokens']):>7} "
            f"{_fmt_tok(hist):>7} {_fmt_tok(tools):>6} "
            f"{_fmt_tok(cats.get('system')):>5} {_fmt_tok(cats.get('skills')):>5} "
            f"{_fmt_tok(cats.get('dynamic_context')):>5} "
            f"{_fmt_tok(cats.get('current_input')):>6}{mark}"
        )
        if is_main:
            prev_prompt = prompt


def _resolve_catalog_limits(
    conn: sqlite3.Connection, endpoint_id: Optional[str], model_id: Optional[str]
) -> ContextLimits:
    """按 CatalogRepository.resolve 的层叠口径近似取 limits（override>probe>entry）。"""
    native: Optional[int] = None
    service: Optional[int] = None
    layers: List[Dict[str, Any]] = []
    if endpoint_id and model_id:
        try:
            row = conn.execute(
                "SELECT data FROM model_catalog_overrides "
                "WHERE endpoint_id=? AND model_id=?",
                (endpoint_id, model_id),
            ).fetchone()
            if row:
                layers.append(json.loads(row[0] or "{}").get("patch") or {})
        except (sqlite3.Error, TypeError, ValueError):
            pass
        try:
            row = conn.execute(
                "SELECT effective_data FROM model_catalog_probes "
                "WHERE endpoint_id=? AND model_id=?",
                (endpoint_id, model_id),
            ).fetchone()
            if row:
                layers.append(json.loads(row[0] or "{}"))
        except (sqlite3.Error, TypeError, ValueError):
            pass
        try:
            row = conn.execute(
                "SELECT provider, catalog_model_id FROM model_catalog_bindings "
                "WHERE endpoint_id=? AND model_id=?",
                (endpoint_id, model_id),
            ).fetchone()
            if row:
                erow = conn.execute(
                    "SELECT data FROM model_catalog_entries "
                    "WHERE provider=? AND model_id=? LIMIT 1",
                    (row[0], row[1]),
                ).fetchone()
                if erow:
                    layers.append(json.loads(erow[0] or "{}"))
        except (sqlite3.Error, TypeError, ValueError):
            pass
    for layer in layers:
        if native is None and _parse_positive_int(layer.get("native")):
            native = _parse_positive_int(layer.get("native"))
        if service is None and _parse_positive_int(layer.get("service")):
            service = _parse_positive_int(layer.get("service"))
    return ContextLimits(native=native, service=service)


def show_threshold_config(
    conn: sqlite3.Connection,
    sid: str,
    session: Dict[str, Any],
    last_model: Optional[str],
    tools_tokens: Optional[int],
) -> None:
    _hr("当前配置下的阈值复算（下一轮请求将生效的口径）")
    settings = _app_settings(conn)
    selections = settings.get("modelSelections") or {}
    chat_sel = selections.get("chatModel") or {}
    max_context = settings.get("maxContext")
    auto_context = settings.get("autoContext")

    # 会话级模型覆盖（preferences.session_model_overrides）
    overrides: Dict[str, str] = {}
    raw_ov = _pref(conn, "session_model_overrides")
    if raw_ov:
        try:
            parsed = json.loads(raw_ov)
            if isinstance(parsed, dict):
                overrides = parsed
        except (TypeError, ValueError):
            pass
    override_model = overrides.get(sid)
    model_id = override_model or chat_sel.get("modelId") or last_model
    endpoint_id = chat_sel.get("endpointId")

    print(f"聊天模型选择    : endpoint={endpoint_id} model={chat_sel.get('modelId')}")
    if override_model:
        print(f"会话级模型覆盖  : {override_model}")
    if last_model and last_model != model_id:
        print(f"末轮实际请求模型: {last_model}")
    print(f"maxContext      : {max_context}   autoContext: {auto_context}")
    print(
        "env 覆盖        : "
        f"SAGE_COMPACT_THRESHOLD={os.environ.get('SAGE_COMPACT_THRESHOLD')!r}  "
        f"SAGE_RUN_CTX_BUDGET_TOKENS={os.environ.get('SAGE_RUN_CTX_BUDGET_TOKENS')!r}  "
        f"SAGE_HISTORY_TOKEN_BUDGET={os.environ.get('SAGE_HISTORY_TOKEN_BUDGET')!r}  "
        f"SAGE_COMPACT_TRIGGER_RATIO="
        f"{os.environ.get('SAGE_COMPACT_TRIGGER_RATIO')!r}"
    )
    print(
        "preferences     : "
        f"compact_threshold_tokens={_pref(conn, 'compact_threshold_tokens')!r}"
    )

    # 有效窗口
    limits = _resolve_catalog_limits(conn, endpoint_id, model_id)
    print(
        f"catalog limits  : native={limits.native} service={limits.service} "
        f"（未知模型静态表回退={model_context_window(model_id)}）"
    )
    window: Optional[int]
    if endpoint_id and model_id:
        if auto_context is True:
            window = effective_window(
                limits, automatic=True, fixed=4096, model_id=model_id
            )
            if max_context:
                window = min(window, int(max_context))
        elif auto_context is False and max_context:
            window = effective_window(
                limits, automatic=False, fixed=int(max_context), model_id=model_id
            )
        else:
            window = effective_window(
                limits, automatic=True, fixed=4096, model_id=model_id
            )
    else:
        window = sanitize_manual_window(max_context, model_id)
    print(f"有效上下文窗口  : {window}")

    # 显式阈值（env > preferences），<=0 视为自动
    explicit = _parse_positive_int(os.environ.get("SAGE_COMPACT_THRESHOLD"))
    if explicit is None:
        explicit = _parse_positive_int(_pref(conn, "compact_threshold_tokens"))
    if explicit is not None:
        threshold = explicit
        print(f"压缩阈值（显式）: {threshold}")
    elif window:
        threshold = derive_compact_threshold(
            window,
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            tools_tokens=tools_tokens or 0,
        )
        if threshold <= 0:
            fallback = resolve_history_budget(None)
            threshold = min(fallback, window)
        print(
            f"压缩阈值（窗口派生）: {threshold} "
            f"（= window {window} − output {DEFAULT_MAX_OUTPUT_TOKENS} − 13k 缓冲"
            f"（上限 90% 窗口）− tools {tools_tokens or 0}）"
        )
    else:
        threshold = resolve_history_budget(None)
        print(f"压缩阈值（无窗口回退 18k 口径）: {threshold}")
    print(f"保留区预算(keep_recent): {resolve_retain_tokens(threshold)}")
    print(f"消息数地板              : {MIN_COMPACT_MESSAGE_COUNT} 条（不足不触发）")
    print(
        "提示: 改 autoContext 或 compact_threshold_tokens（0=自动）会改变上述阈值；"
        "显式阈值 > 窗口 90% 时后端告警一次但不阻断。"
    )

    # 与最近一次真实请求对比
    row = conn.execute(
        "SELECT prompt_tokens FROM usage_events WHERE session_id = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (sid,),
    ).fetchone()
    if row is not None and threshold:
        last_prompt = int(row["prompt_tokens"] or 0)
        pct = last_prompt / threshold * 100 if threshold else 0
        print(
            f"最近一次请求 prompt={last_prompt} 占阈值 {pct:.1f}%"
            + ("（≥100% → 下一轮就会触发压缩）" if last_prompt >= threshold else "")
        )


def show_logs(db_path: Path, sid: str, max_lines: int) -> None:
    _hr("后端日志（含 session id 且与压缩/上下文相关）")
    logs_dir = resolve_logs_dir(db_path)
    if logs_dir is None:
        print("找不到日志目录")
        return
    print(f"日志目录: {logs_dir}")
    keywords = ("压缩", "compact", "[M1]", "[M3]", "[M4]", "摘要", "threshold", "tokens")
    found = 0
    files = sorted(logs_dir.glob("sage_*.log"), reverse=True)[:7]
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if sid not in line:
                        continue
                    lowered = line.lower()
                    if not any(k.lower() in lowered for k in keywords):
                        continue
                    print(f"[{path.name}] {line.rstrip()[:400]}")
                    found += 1
                    if found >= max_lines:
                        print(f"…（达到 {max_lines} 行上限）")
                        return
        except OSError:
            continue
    if found == 0:
        print("未命中（压缩日志行含 [M4] session=<id> 自动压缩完成 等字样）")


def list_sessions(conn: sqlite3.Connection, limit: int) -> None:
    _hr("最近会话")
    for r in conn.execute(
        "SELECT id, title, updated_at, message_count FROM sessions "
        "ORDER BY updated_at DESC LIMIT ?",
        (limit,),
    ):
        print(
            f"  {r['id']}  {_ts(r['updated_at'])}  msgs={r['message_count']}  {r['title']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "session_id", nargs="?", help="会话 id 或唯一前缀（缺省配合 --current）"
    )
    parser.add_argument("--current", action="store_true", help="使用当前会话")
    parser.add_argument("--list", action="store_true", help="列出最近会话")
    parser.add_argument("--db", help="sage.db 路径（缺省自动解析）")
    parser.add_argument(
        "--usage-limit", type=int, default=120, help="usage 时间线最多显示行数"
    )
    parser.add_argument(
        "--log-lines", type=int, default=40, help="日志最多显示行数"
    )
    args = parser.parse_args()

    db_path = resolve_db_path(args.db)
    conn = open_db(db_path)
    print(f"DB: {db_path}  (mtime={_ts(db_path.stat().st_mtime * 1000)})")

    if args.list:
        list_sessions(conn, 20)
        return

    if args.current and not args.session_id:
        current = _pref(conn, "current_session_id")
        if not current:
            raise SystemExit("preferences 中没有 current_session_id，请直接传会话 id")
        args.session_id = current
    if not args.session_id:
        parser.error("需要 session_id，或用 --current / --list")

    session = find_session(conn, args.session_id)
    sid = session["id"]

    last_model_row = conn.execute(
        "SELECT model FROM messages WHERE session_id = ? AND model IS NOT NULL "
        "AND model != '' ORDER BY created_at DESC LIMIT 1",
        (sid,),
    ).fetchone()
    last_model = last_model_row[0] if last_model_row else None
    tools_row = conn.execute(
        "SELECT context_breakdown FROM usage_events "
        "WHERE session_id = ? AND context_breakdown IS NOT NULL "
        "ORDER BY created_at DESC LIMIT 1",
        (sid,),
    ).fetchone()
    tools_tokens = None
    if tools_row is not None:
        cats = _parse_breakdown(tools_row[0]).get("categories") or {}
        tools_tokens = cats.get("tools")

    show_session_overview(conn, session)
    show_compaction_events(conn, sid)
    show_session_events(conn, sid)
    show_messages_compaction(conn, sid)
    show_usage_timeline(conn, sid, args.usage_limit)
    show_threshold_config(conn, sid, session, last_model, tools_tokens)
    show_logs(db_path, sid, args.log_lines)


if __name__ == "__main__":
    main()
