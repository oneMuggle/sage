# ruff: noqa: UP006, UP007, UP035, UP045
# release/win7（Python 3.8）兼容：保留 typing 注解写法
"""压缩前记忆落盘（memory flush，P2-D，对标 ZCode / minimax memory flush）。

背景：LLM 历史压缩只把摘要作为续接消息落库 —— 被摘要替换的细节（决策、
路径、关键事实、待办）此后只以摘要正文存在，再次压缩 / 话题切换会继续
有损。记忆系统（episodic / semantic）位于压缩替换范围之外，且每轮压缩
**之后**都会重新注入（legacy：``get_context_with_hits()`` 注入尾部；
hex：每轮 ``retrieve()``）—— 写进记忆即可在压缩后存活。

做法：压缩成功落盘后，把摘要的结构化小节拆成少量 episodic 记忆
（``source=compaction_flush`` 标记），走冲突消解去重（NOOP 不重复写），
写入前凭证脱敏 + 安全扫描。

门控与失败语义（全部 fail-open，绝不外抛）：

- ``enabled=False``（如临时聊天 memory_mode=off）或 ``autoMemory=False``
  → 不写；
- 单条被严格扫描拦截 → 跳过该条；
- 任何异常只记 warning，调用方（压缩主路径）不受影响。
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

from backend.chat.credential_redaction import redact_secrets

logger = logging.getLogger(__name__)

#: 落盘的摘要小节（顺序即写入顺序）。刻意跳过「目标」（会话局部且已在
#: 续接摘要里）、「错误与修复」（多为过程性噪声）、「当前状态与下一步」
#: （状态会继续变化，落库即过时）与「上次摘要」（防"摘要的摘要"递归）。
FLUSH_SECTIONS: Tuple[str, ...] = ("决策", "涉及文件与代码", "关键事实", "待办事项")
#: 单条事实字符上限（超长摘要小节截断，防记忆膨胀）
MAX_FACT_CHARS = 600
#: 每次压缩最多写入的事实条数
MAX_FACTS = 4
#: 无实质内容的小节取值（大小写不敏感比较）
_PLACEHOLDER_VALUES = frozenset(
    {"无", "（无）", "(无)", "-", "暂无", "无。", "none", "n/a", "na"}
)
#: 摘要小节标题格式：``## 小节名``（``###`` 等子标题不匹配）
_SECTION_RE = re.compile(r"^##\s+(?P<name>[^\n#]+?)\s*$", re.MULTILINE)


def parse_summary_sections(text: str) -> Dict[str, str]:
    """按 ``## <小节名>`` 切分摘要正文；忽略「上次摘要」小节。

    重复同名小节保留首个出现（压缩器契约下不应重复，这里只做防御）。
    """
    if not text:
        return {}
    matches = list(_SECTION_RE.finditer(text))
    sections: Dict[str, str] = {}
    for index, match in enumerate(matches):
        name = match.group("name").strip()
        if not name or "上次摘要" in name:
            continue
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        if name not in sections:
            sections[name] = text[start:end].strip()
    return sections


def build_flush_facts(summary: str) -> List[Tuple[str, str]]:
    """从摘要提取待落盘事实：``[(小节名, 脱敏后的正文), ...]``。

    - 只取 ``FLUSH_SECTIONS``；
    - 凭证脱敏（P0 ``redact_secrets``）后跳过空值与占位（「无」等）；
    - 单条截断 ``MAX_FACT_CHARS``；跨节去重；最多 ``MAX_FACTS`` 条。
    """
    sections = parse_summary_sections(summary)
    facts: List[Tuple[str, str]] = []
    seen: set = set()
    for section in FLUSH_SECTIONS:
        raw = (sections.get(section) or "").strip()
        if not raw:
            continue
        cleaned = redact_secrets(raw).strip()
        if not cleaned or cleaned.lower() in _PLACEHOLDER_VALUES:
            continue
        if len(cleaned) > MAX_FACT_CHARS:
            cleaned = cleaned[: MAX_FACT_CHARS - 1] + "…"
        if cleaned in seen:
            continue
        seen.add(cleaned)
        facts.append((section, cleaned))
        if len(facts) >= MAX_FACTS:
            break
    return facts


def _auto_memory_enabled() -> bool:
    """读 ``app_settings.autoMemory``；读不到按开启处理（fail-open）。"""
    try:
        from backend.data.settings_repo import SettingsRepository

        settings = SettingsRepository().get_json("app_settings")
    except Exception:  # noqa: BLE001 — 设置读取失败不影响压缩主流程
        return True
    if isinstance(settings, dict):
        return bool(settings.get("autoMemory", True))
    return True


def flush_compaction_summary(
    session_id: str,
    summary: str,
    *,
    memory_manager: Optional[object] = None,
    agent_id: Optional[str] = None,
    enabled: bool = True,
) -> int:
    """把压缩摘要的结构化小节写入 episodic 记忆（best-effort）。

    Args:
        session_id: 目标会话（记忆按会话关联，注入侧据此优先召回）。
        summary: **未拼接 running-work 等附录的原始摘要正文**。
        memory_manager: 测试注入用；None → 全局 ``get_memory_manager()``。
        agent_id: 专家私有层归属；None = 共享层。
        enabled: 调用方门控（如临时聊天 memory_mode=off → False）。

    Returns:
        实际提交写入的条数（被扫描阻断 / 占位 / 重复的不计）。
    """
    if not enabled or not summary:
        return 0
    try:
        if not _auto_memory_enabled():
            return 0
        facts = build_flush_facts(summary)
        if not facts:
            return 0
        manager = memory_manager
        if manager is None:
            from backend.memory import get_memory_manager

            manager = get_memory_manager()
        from backend.memory.safety import get_scanner

        scanner = get_scanner()
        written = 0
        for section, text in facts:
            try:
                scan = scanner.scan_write(text)
                if getattr(scan, "blocked", False):
                    logger.debug(
                        "压缩记忆落盘被扫描拦截(跳过): session=%s section=%s",
                        session_id,
                        section,
                    )
                    continue
                manager.memorize_with_conflict_check(
                    content=f"压缩摘要（{section}）：{text}",
                    memory_type="episodic",
                    importance=7,
                    tags=["compaction_flush"],
                    metadata={
                        "source": "compaction_flush",
                        "section": section,
                        "session_id": session_id,
                    },
                    session_id=session_id,
                    agent_id=agent_id,
                    title=f"压缩摘要 · {section}",
                )
                written += 1
            except Exception as exc:  # noqa: BLE001 — 单条失败不影响其余
                logger.warning("压缩记忆落盘单条失败(忽略): %s", exc)
        return written
    except Exception as exc:  # noqa: BLE001 — 落盘失败绝不影响压缩结果
        logger.warning("压缩记忆落盘失败(忽略): %s", exc)
        return 0


__all__ = [
    "FLUSH_SECTIONS",
    "MAX_FACT_CHARS",
    "MAX_FACTS",
    "build_flush_facts",
    "flush_compaction_summary",
    "parse_summary_sections",
]
