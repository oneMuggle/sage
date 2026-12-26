"""Memory Extractor - LLM 驱动的记忆事实提取

从对话中提取原子事实，类似 Mem0 的 Extractor 模块。
当 LLM 不可用时，降级为基于关键词的简单提取。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from backend.memory.time_utils import to_ms as _to_ms
from backend.memory.title_text import derive_title

logger = logging.getLogger(__name__)

# ---- M2 时间双维：occurred_at 解析 -----------------------------------------

_OCC_YMD_RE = re.compile(r"^(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?$")
_OCC_YM_RE = re.compile(r"^(\d{4})[-/年](\d{1,2})月?$")
_OCC_Y_RE = re.compile(r"^(\d{4})年?$")


def _parse_occurred_at(  # noqa: PLR0911 — 逐格式早退，可读性优先
    value: Any, precision: Any = None
) -> Tuple[Optional[int], Optional[str]]:
    """把 LLM 输出的 occurred_at（日期字符串/时间戳）归一为 (ms, precision)。

    支持 ``YYYY-MM-DD``（day）、``YYYY-MM`` / ``YYYY年M月``（month）、
    ``YYYY`` / ``YYYY年``（year）、ISO datetime（取日期）与数字时间戳。
    无法解析返回 ``(None, None)`` —— 绝不因脏输出中断提取。
    """
    if value is None:
        return None, None
    prec = str(precision or "").strip().lower() or None
    if prec not in ("day", "month", "year"):
        prec = None
    if isinstance(value, (int, float)):  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
        ms = _to_ms(value)
        return (ms, prec or "day") if ms is not None else (None, None)
    text = str(value).strip()
    if not text:
        return None, None
    text = text.replace("T", " ").split(" ")[0].strip()
    try:
        m = _OCC_YMD_RE.match(text)
        if m:
            dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))  # noqa: DTZ001
            return int(dt.timestamp() * 1000), prec or "day"
        m = _OCC_YM_RE.match(text)
        if m:
            dt = datetime(int(m.group(1)), int(m.group(2)), 1)  # noqa: DTZ001
            return int(dt.timestamp() * 1000), prec or "month"
        m = _OCC_Y_RE.match(text)
        if m:
            dt = datetime(int(m.group(1)), 1, 1)  # noqa: DTZ001
            return int(dt.timestamp() * 1000), prec or "year"
    except ValueError:
        return None, None
    if text.isdigit():
        ms = _to_ms(int(text))
        if ms is not None:
            return ms, prec or "day"
    return None, None

# ---------------------------------------------------------------------------
# 提取门槛 —— 高价值信号关键词
# ---------------------------------------------------------------------------
#
# 短消息默认会被跳过（避免纯寒暄被当成事实抽取）；但如果命中任一关键词，
# 即便很短也会放行，因为这类信息即使短也值得长期记忆（用户身份、强烈偏好、
# 重要决策）。关键词按「类别 → 具体表达」组织，便于后续扩展。
#
# 注意：这里只用子串匹配（不用正则），性能更好，且对中文 LLM 输出足够
# 鲁棒——正则里 ``\b`` 边界对中文分词不稳定，反而容易漏。
HIGH_VALUE_KEYWORDS: tuple = (
    # 用户身份（"我是后端工程师，专做 Python"）
    "我是专家",
    "我是工程师",
    "我是开发者",
    "我是研究员",
    "我是设计师",
    "我是产品经理",
    "我是架构师",
    # 强烈偏好 / 禁令（"永远不要用 class"）
    "永远不",
    "不要用",
    "不要再",
    "绝不做",
    "禁止使用",
    # 重要决策（"我们决定用 TypeScript"）
    "我们决定",
    "我们选择",
    "我们采用",
    "我们改用",
    # 显式偏好（"我偏好函数式"）
    "我喜欢",
    "我偏好",
    "我习惯",
)

# 提取提示词（借鉴 Mem0 的 fact extraction prompt）
# 注意：category 只允许 preference/goal/environment，与
# extract_and_store_memory() 的 profile_categories 路由白名单完全对齐。
# 若允许 fact/event 等类别，会被路由到 episodic memory 而非用户画像库，
# 导致画像长期为空（review 2026-10 发现此问题）。
EXTRACTION_PROMPT = """从以下对话中提取值得记住的关键事实。每个事实应该是：
- 独立的、原子化的（一个事实一句话）
- 长期有效的（不是临时的状态）
- 关于用户的偏好、习惯、身份、目标等
- 或关于本机运行环境的长期事实（category=environment）：如操作系统/PowerShell
  版本限制及可用替代写法、python/node 的实际路径与版本、环境类报错的
  已验证解决方案。这类事实 importance 给 8-10，tags 含 "environment"
- 只记录长期稳定、未来仍有用的事实；不要记录寒暄、一次性任务状态、
  临时调试信息或本轮即可丢弃的中间结论

工具执行观察（本轮工具返回的环境事实，如 shell 降级提示；可作为
environment 类事实的直接来源）：
{tool_observations}

对话内容：
[用户]: {user_message}
[助手]: {assistant_message}

已知事实（避免重复）：
{existing_facts}

以 JSON 数组格式输出，每项包含：
- content: 事实内容（一句话，中文）
- title: 事实的短标题（≤ 20 字，可独立概括内容，不要照抄整句；
  例："用户偏好函数式编程"）
- importance: 重要性 1-10（环境/版本类 8-10，偏好/身份类 7-9，普通事实 4-6）
- category: **只允许以下三种**：
  - preference：用户偏好、沟通风格、工作习惯、身份特征
  - goal：用户当前目标、计划、关注方向
  - environment：本机运行环境的长期事实（工具链/版本/路径/限制）
- tags: 相关标签（1-3 个）
- occurred_at: **仅当事实涉及明确时间点的事件**（如"上周我们决定…"）时，
  以今天（{today}）为参照换算成绝对日期，格式 YYYY-MM-DD（粗粒度可给
  YYYY-MM 或 YYYY）；长期偏好/身份/环境事实留 null
- occurred_precision: occurred_at 的精度 day | month | year（无 occurred_at 留 null）
- perspective: 事实视角 —— world（关于用户或外部世界的事实，用户自述默认 world）
  或 experience（**助手自己**的动作、结果、经验，如"我修改了构建脚本并验证通过"）
- entities: 事实中出现的实体名列表（人物/组织/项目/产品/技术名词，保留原文
  不翻译，最多 5 个；没有给 []）
- caused_by: 可选。**仅当事实明确陈述因果关系**（如「因为 X 所以 Y」「改用 A 是因为…」）时，
  给出直接原因 X 的简短描述（≤ 30 字）；没有给 null

**重要**：不要把 category 写成 fact 或 event，这两类无法被记忆系统正确处理。
所有关于用户的事实都应归入 preference 或 goal；环境事实归入 environment。

如果没有值得提取的事实，返回空数组 []。
只输出 JSON，不要其他文字。"""

# 已知事实注入 prompt 的字符预算——控制 LLM 输入成本，同时保证
# 最相关的事实一定进 prompt（按输入顺序，越靠前越相关）。
EXISTING_FACTS_CHAR_BUDGET = 1200

# 判定"已知事实与本轮相关"所需的最小 token 交集数
_MIN_TOKEN_OVERLAP = 1


def _token_set(text: str) -> set:
    """jieba 分词后的 token 集合（去空白、去单字符噪声）。"""
    from backend.memory.chinese_tokenizer import tokenize

    tokens = tokenize(text).split()
    return {t for t in tokens if len(t) > 1}


def _select_existing_facts(
    query: str,
    facts: List[str],
    budget: int = EXISTING_FACTS_CHAR_BUDGET,
) -> List[str]:
    """按相关性 + 字符预算挑选要注入 prompt 的已知事实。

    原来只是 ``existing_facts[:20]`` —— 前 20 条既可能与本轮无关，
    又可能因为单条很长而把 prompt 撑爆。这里改成两步：

    1. 相关性过滤：与本轮对话无 token 交集的事实直接丢弃
       （FTS5 的 OR 匹配会捞回大量仅有一个泛化词命中的弱相关行）
    2. 字符预算：按输入顺序（调用方已按相关性降序）累加，超预算即停；
       单条超长时截断并加省略号，保证预算不被突破

    Args:
        query: 本轮对话文本（用户消息 + 助手消息），用于相关性判定
        facts: 已知事实列表，越靠前越相关
        budget: 注入 prompt 的字符预算

    Returns:
        选中的已知事实文本列表
    """
    if not facts:
        return []

    query_tokens = _token_set(query or "")
    selected: List[str] = []
    used = 0

    for raw in facts:
        text = (raw or "").strip()
        if not text:
            continue
        if query_tokens:
            fact_tokens = _token_set(text)
            overlap = len(query_tokens & fact_tokens)
            if overlap < _MIN_TOKEN_OVERLAP:
                continue
        remaining = budget - used
        if remaining <= 0:
            break
        if len(text) > remaining:
            # 预留 1 字符给省略号，保证单条也不突破预算
            text = text[: max(remaining - 1, 0)].rstrip() + "…"
        if not text:
            break
        selected.append(text)
        used += len(text) + 1

    return selected

<<<<<<< HEAD
=======
# 提取提示词（借鉴 Mem0 的 fact extraction prompt）
# 注意：category 只允许 preference/goal/environment，与
# extract_and_store_memory() 的 profile_categories 路由白名单完全对齐。
# 若允许 fact/event 等类别，会被路由到 episodic memory 而非用户画像库，
# 导致画像长期为空（review 2026-10 发现此问题）。
EXTRACTION_PROMPT = """从以下对话中提取值得记住的关键事实。每个事实应该是：
- 独立的、原子化的（一个事实一句话）
- 长期有效的（不是临时的状态）
- 关于用户的偏好、习惯、身份、目标等
- 或关于本机运行环境的长期事实（category=environment）：如操作系统/PowerShell
  版本限制及可用替代写法、python/node 的实际路径与版本、环境类报错的
  已验证解决方案。这类事实 importance 给 8-10，tags 含 "environment"
- 只记录长期稳定、未来仍有用的事实；不要记录寒暄、一次性任务状态、
  临时调试信息或本轮即可丢弃的中间结论

工具执行观察（本轮工具返回的环境事实，如 shell 降级提示；可作为
environment 类事实的直接来源）：
{tool_observations}

对话内容：
[用户]: {user_message}
[助手]: {assistant_message}

已知事实（避免重复）：
{existing_facts}

以 JSON 数组格式输出，每项包含：
- content: 事实内容（一句话，中文）
- title: 事实的短标题（≤ 20 字，可独立概括内容，不要照抄整句；
  例："用户偏好函数式编程"）
- importance: 重要性 1-10（环境/版本类 8-10，偏好/身份类 7-9，普通事实 4-6）
- category: **只允许以下三种**：
  - preference：用户偏好、沟通风格、工作习惯、身份特征
  - goal：用户当前目标、计划、关注方向
  - environment：本机运行环境的长期事实（工具链/版本/路径/限制）
- tags: 相关标签（1-3 个）
- occurred_at: **仅当事实涉及明确时间点的事件**（如"上周我们决定…"）时，
  以今天（{today}）为参照换算成绝对日期，格式 YYYY-MM-DD（粗粒度可给
  YYYY-MM 或 YYYY）；长期偏好/身份/环境事实留 null
- occurred_precision: occurred_at 的精度 day | month | year（无 occurred_at 留 null）
- perspective: 事实视角 —— world（关于用户或外部世界的事实，用户自述默认 world）
  或 experience（**助手自己**的动作、结果、经验，如"我修改了构建脚本并验证通过"）
- entities: 事实中出现的实体名列表（人物/组织/项目/产品/技术名词，保留原文
  不翻译，最多 5 个；没有给 []）
- caused_by: 可选。**仅当事实明确陈述因果关系**（如「因为 X 所以 Y」「改用 A 是因为…」）时，
  给出直接原因 X 的简短描述（≤ 30 字）；没有给 null

**重要**：不要把 category 写成 fact 或 event，这两类无法被记忆系统正确处理。
所有关于用户的事实都应归入 preference 或 goal；环境事实归入 environment。

如果没有值得提取的事实，返回空数组 []。
只输出 JSON，不要其他文字。"""


>>>>>>> origin/main
class MemoryExtractor:
    """基于 LLM 的记忆事实提取器

    Example:
        >>> extractor = MemoryExtractor(llm_client)
        >>> facts = await extractor.extract(
        ...     "我喜欢吃火锅",
        ...     "好的，我记住了，你喜欢吃火锅",
        ...     existing_facts=["用户喜欢日料"]
        ... )
        >>> # 返回 [{"content": "用户喜欢吃火锅", "importance": 7, ...}]
    """

    def __init__(self, llm_client: Optional[Any] = None) -> None:
        """初始化提取器

        Args:
            llm_client: LLM 客户端（支持 chat() 方法）。
                       如果为 None，降级为关键词提取。
        """
        self._llm = llm_client

    async def extract(
        self,
        user_message: str,
        assistant_message: str,
        existing_facts: Optional[List[str]] = None,
        tool_observations: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """从对话中提取事实

        Args:
            user_message: 用户消息内容
            assistant_message: 助手回复内容
            existing_facts: 已知事实列表（用于去重）
            tool_observations: 本轮工具执行观察到的环境事实文本（可选，
                如 shell 降级提示），参与 environment 类事实的提取

        Returns:
            提取的事实列表，每项包含 content/importance/category/tags
        """
        # 双向门槛：短消息默认跳过（避免纯寒暄被当成事实），但命中
        # HIGH_VALUE_KEYWORDS 时仍放行（"我喜欢 ruff"、"我们决定用 TS" 等）
        if not self._should_extract(user_message, assistant_message):
            return []

        if self._llm is not None:
            try:
                return await self._extract_with_llm(
                    user_message,
                    assistant_message,
                    existing_facts or [],
                    tool_observations or "",
                )
            except Exception as e:
                logger.warning(f"LLM 事实提取失败，降级为关键词提取: {e}")

        # 降级：关键词提取
        return self._extract_with_keywords(user_message)

    async def _extract_with_llm(
        self,
        user_message: str,
        assistant_message: str,
        existing_facts: List[str],
        tool_observations: str = "",
    ) -> List[Dict[str, Any]]:
        """使用 LLM 提取事实"""
        selected_facts = _select_existing_facts(
            f"{user_message} {assistant_message}", existing_facts
        )
        prompt = EXTRACTION_PROMPT.format(
            user_message=user_message[:500],
            assistant_message=assistant_message[:500],
            existing_facts="\n".join(selected_facts) if selected_facts else "（无）",
            tool_observations=tool_observations[:500].strip() or "（无）",
            today=date.today().isoformat(),  # noqa: DTZ011 — 本地日期作 prompt 参照
        )

        # 调用 LLM（兼容 LLMPort 和简单 chat() 接口）
        try:
            # 尝试 LLMPort 风格（Message 对象）
            from backend.domain.message import Message

            response_msg = await self._llm.chat(
                messages=[Message(role="user", content=prompt)],
            )
            content = (
                response_msg.content if hasattr(response_msg, "content") else str(response_msg)
            )
        except (ImportError, TypeError, AttributeError):
            # 降级：简单 chat() 接口
            response = await self._llm.chat(
                messages=[{"role": "user", "content": prompt}],
            )
            content = response if isinstance(response, str) else response.get("content", "")

        # 解析 JSON 响应
        try:
            facts = json.loads(content)
        except json.JSONDecodeError:
            if "```json" in content:
                json_str = content.split("```json")[1].split("```")[0]
                facts = json.loads(json_str)
            elif "```" in content:
                json_str = content.split("```")[1].split("```")[0]
                facts = json.loads(json_str)
            else:
                logger.warning(f"无法解析 LLM 提取结果为 JSON: {content[:100]}")
                return []

        if not isinstance(facts, list):
            return []

        # 验证和清理每个事实
        valid_facts = []
        for fact in facts:
            if isinstance(fact, dict) and "content" in fact:
                fact_content = str(fact["content"])[:200]
                # 2026-11-17 记忆详情化：LLM 给出的短标题优先；缺失时
                # 确定性推导（不额外调用 LLM）。
                fact_title = str(fact.get("title") or "").strip()[:60]
                entry: Dict[str, Any] = {
                    "content": fact_content,
                    "title": fact_title or derive_title(fact_content),
                    "importance": min(max(int(fact.get("importance", 5)), 1), 10),
<<<<<<< HEAD
                    # F4 — LLM may still emit the old vocabulary
                    # (preference/fact/goal/event) or an unknown category;
                    # normalize to the new taxonomy (user_pref /
                    # project_fact / decision / task_summary /
                    # cross_session_pattern), falling back to the keyword
                    # heuristic.
                    "category": self._normalize_category(
                        str(fact.get("category", "project_fact")),
                        content=str(fact["content"]),
                    ),
=======
                    "category": fact.get("category", "fact"),
>>>>>>> origin/main
                    "tags": fact.get("tags", [])[:3],
                }
                # M2 时间双维：可选事件发生时间（LLM 给的绝对日期 → ms）
                occurred_ms, occurred_precision = _parse_occurred_at(
                    fact.get("occurred_at"), fact.get("occurred_precision")
                )
                if occurred_ms is not None:
                    entry["occurred_at"] = occurred_ms
                    entry["occurred_precision"] = occurred_precision
                # M3 事实视角（按说话人判定；缺省 world）
                perspective = str(fact.get("perspective") or "").strip().lower()
                entry["perspective"] = (
                    perspective
                    if perspective in ("world", "experience")
                    else "world"
                )
                # M4 实体名（人物/组织/项目/技术名词，保留原文；≤5 个）
                raw_entities = fact.get("entities")
                if isinstance(raw_entities, list):
                    entities: List[str] = []
                    for raw_name in raw_entities:
                        name = str(raw_name).strip()
                        if name and name not in entities:
                            entities.append(name[:40])
                        if len(entities) >= 5:
                            break
                    if entities:
                        entry["entities"] = entities
                # M4 后续批次：可选因果原因短语（写入时解析为 caused_by 边）
                caused_by = str(fact.get("caused_by") or "").strip()[:80]
                if caused_by and caused_by.lower() not in ("null", "none"):
                    entry["caused_by"] = caused_by
                valid_facts.append(entry)

        return valid_facts

    def _extract_with_keywords(self, user_message: str) -> List[Dict[str, Any]]:
        """关键词降级提取（无 LLM 时使用）"""
        facts = []

        preference_keywords = ["喜欢", "偏好", "不要", "记得", "设置", "以后", "讨厌", "爱吃"]
        for keyword in preference_keywords:
            if keyword in user_message:
                for sentence in user_message.replace("。", ".").split("."):
                    if keyword in sentence and len(sentence.strip()) > 5:
                        content = f"用户{sentence.strip()}"
                        facts.append(
                            {
                                "content": content,
                                "title": derive_title(content),
                                "importance": 7,
                                "category": self._categorize(sentence),
                                "tags": ["preference"],
                            }
                        )
                        break
                break

        return facts[:3]

    # ------------------------------------------------------------------
    # Task 2.1 / 提取门槛 —— 双向 gate
    # ------------------------------------------------------------------
    #
    # 之前只看长度（太短就跳），结果是两类漏网：
    #   1) 长度刚过阈值的纯寒暄（"好的谢谢"、"收到"）仍被送入提取器，
    #      白白浪费 LLM token / 关键词匹配循环；
    #   2) 很短但含高价值信号的消息（"我喜欢 ruff"）被原 20/50 阈值
    #      放过（恰好用户 15 字、助手 60 字），其实值得保留——这本身
    #      不是漏网，但如果我们上调阈值就会误伤。
    #
    # 双向 gate 同时解决：默认按阈值跳过，但 HIGH_VALUE_KEYWORDS 命中
    # 时强制放行。
    _USER_MSG_THRESHOLD = 30
    _ASSISTANT_MSG_THRESHOLD = 80

    def _should_extract(self, user_message: str, assistant_message: str) -> bool:
        """双向提取门槛：短消息默认跳过，高价值信号命中时放行。"""
        if self._has_high_value_signal(user_message, assistant_message):
            return True
        return not (
            len(user_message) < self._USER_MSG_THRESHOLD
            and len(assistant_message) < self._ASSISTANT_MSG_THRESHOLD
        )

    @staticmethod
    def _has_high_value_signal(user_message: str, assistant_message: str) -> bool:
        """任一消息命中 HIGH_VALUE_KEYWORDS 即返回 True。"""
        combined = f"{user_message or ''} {assistant_message or ''}"
        if not combined.strip():
            return False
        return any(kw in combined for kw in HIGH_VALUE_KEYWORDS)

    # ------------------------------------------------------------------
    # Task 4 / Gap A — memory_category heuristic
    # ------------------------------------------------------------------
    #
    # Simple keyword-based bucketing that maps a fact string to one of:
    # - ``user_pref`` — explicit user preference/habit/identity
    # - ``project_fact`` — anything else (default)
    #
    # ``task_summary`` and ``cross_session_pattern`` are reserved for
    # richer extractor stages (LLM post-processing, multi-session
    # detectors) that ship in later milestones. The heuristic here just
    # needs to never mislabel an explicit preference as project_fact.

    _USER_PREF_KEYWORDS = (
        "喜欢",
        "偏好",
        "讨厌",
        "不要",
        "记得",
        "以后",
        "设置",
        "爱吃",
        "不爱",
        "想",
        "希望",
        "需要",
    )

    # F4 — old-vocabulary → new-taxonomy mapping for LLM-extracted facts.
    _CATEGORY_MAP = {
        "preference": "user_pref",
        "fact": "project_fact",
        "goal": "cross_session_pattern",  # 长期目标跨越多个会话
        "event": "task_summary",  # 单次事件 → 任务完成摘要
    }
    _KNOWN_CATEGORIES = {
        "user_pref",
        "project_fact",
        "decision",
        "task_summary",
        "cross_session_pattern",
    }

    def _categorize(self, text: str) -> str:
        """Map a fact string to its ``memory_category``.

        Preference keywords → ``user_pref``; otherwise → ``project_fact``.
        """
        for kw in self._USER_PREF_KEYWORDS:
            if kw in text:
                return "user_pref"
        return "project_fact"

    def _normalize_category(self, category: str, content: str = "") -> str:
        """Reconcile any category string to the new taxonomy (F4).

        Known new-vocabulary categories pass through unchanged; old-vocabulary
        values (``preference``/``fact``/``goal``/``event``) are mapped; anything
        else falls back to the keyword heuristic.
        """
        mapped = self._CATEGORY_MAP.get(category, category)
        if mapped in self._KNOWN_CATEGORIES:
            return mapped
        return self._categorize(content)
