"""定稿 AI 使用声明（AI-use disclosure）：按常用 venue 披露政策确定性渲染声明草稿。

对标评估 P2-7 剩余子项「AI 使用声明/期刊披露」。参考项目 ARS 的 disclosure mode 有
15 个 venue 级政策 + 一套多阶段协议；本模块取「常用清单」化：内置 15 个常见 venue 的
披露规则 + 通用模板（政策快照取自 ARS 政策数据库），**不调 LLM**：

- ``collect_disclosure_uses(session, artifacts)``：从写作会话与流水线产物链派生实际发生的
  AI 使用类别（大纲 / 分节草稿 / 双语摘要 / 风格校准 / 文献辅助 / 模拟审稿 / 修订 /
  完整性检查 / 演示文稿 / 过程记录）；
- ``affected_sections(session)``：受影响章节（大纲节标题）；
- ``render_ai_disclosure(...)``：按 venue 模板（占位符 ``{tool}`` / ``{uses}`` /
  ``{sections}``）渲染声明正文 + 放置位置 + 必需要素 + 作者规则 + 政策快照。

声明是**草稿**：投稿前请对照期刊最新要求核对。typing 一律 Py3.8 原生形态。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_TOOL_NAME_EN = "Sage (an LLM-based AI research assistant)"
DEFAULT_TOOL_NAME_ZH = "Sage（AI 科研助手）"
MAX_TOOL_NAME_CHARS = 120


@dataclass(frozen=True)
class DisclosureUse:
    """一类 AI 使用（key + 中英文标签）。"""

    key: str
    label_en: str
    label_zh: str


#: 可派生的 AI 使用类别（元组顺序即渲染顺序）。
DISCLOSURE_USES: Tuple[DisclosureUse, ...] = (
    DisclosureUse("outline", "outline generation", "章节大纲生成"),
    DisclosureUse("drafting", "section drafting assistance", "分节草稿撰写"),
    DisclosureUse(
        "bilingual_abstract",
        "bilingual abstract and keyword generation",
        "双语摘要与关键词生成",
    ),
    DisclosureUse("style_profile", "writing-style calibration", "写作风格校准"),
    DisclosureUse(
        "literature_search",
        "literature search and organization assistance",
        "文献检索与整理",
    ),
    DisclosureUse("peer_review_simulation", "simulated peer review", "模拟审稿"),
    DisclosureUse(
        "revision_assistance",
        "revision coaching and patch suggestions",
        "修订辅助与补丁建议",
    ),
    DisclosureUse(
        "integrity_check",
        "integrity (AI-research failure mode) checking",
        "完整性检查",
    ),
    DisclosureUse("presentation", "presentation slide generation", "演示文稿生成"),
    DisclosureUse(
        "process_reflection",
        "process record and reflection summary generation",
        "过程记录与自省摘要生成",
    ),
)
_USES_BY_KEY: Dict[str, DisclosureUse] = {use.key: use for use in DISCLOSURE_USES}

#: 流水线产物 kind（任一命中即计入）→ 使用类别 key。
_ARTIFACT_KIND_USES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("literature_run", "passport"), "literature_search"),
    (("review_report",), "peer_review_simulation"),
    (("revision_delta",), "revision_assistance"),
    (("integrity_report",), "integrity_check"),
    (("presentation",), "presentation"),
    (("process_record",), "process_reflection"),
)


@dataclass(frozen=True)
class VenueDisclosureProfile:
    """单个 venue 的 AI 披露政策（常用清单条目）。"""

    key: str
    name: str
    aliases: Tuple[str, ...]
    language: str  # "en" | "zh"
    placement: str
    required_elements: Tuple[str, ...]
    authorship_rule: str
    statement_template: str
    source_url: str
    access_date: str
    policy_note: str = ""


#: 常用 venue 披露政策清单（15 个 venue + 通用；政策快照取自 ARS 政策数据库，投稿前请核对官网）。
VENUE_PROFILES: Tuple[VenueDisclosureProfile, ...] = (
    VenueDisclosureProfile(
        key="generic",
        name="通用（未指定期刊）",
        aliases=("通用", "default"),
        language="en",
        placement=(
            "按目标期刊要求放入 Methods 或 Acknowledgements；"
            "未指定期刊时建议放在致谢或单独声明小节"
        ),
        required_elements=(
            "使用的 AI 工具名称",
            "AI 协助的具体任务",
            "受影响的稿件部分",
            "作者已审阅并对内容负责",
        ),
        authorship_rule="AI 工具不得列为作者",
        statement_template=(
            "AI use disclosure: In preparing this manuscript, the authors used {tool} "
            "for {uses}. Affected parts of the manuscript: {sections}. The authors "
            "reviewed and edited all AI-assisted content and take full responsibility "
            "for the content of this manuscript. AI tools were not used as an author."
        ),
        source_url="",
        access_date="",
        policy_note="通用模板，不对应特定期刊政策；请按目标期刊的 AI 披露要求调整。",
    ),
    VenueDisclosureProfile(
        key="iclr",
        name="ICLR（会议）",
        aliases=("international conference on learning representations",),
        language="en",
        placement="论文正文中的专门段落（通常在引言末尾或致谢）",
        required_elements=(
            "使用的具体工具",
            "具体协助任务",
            "「The authors take full responsibility for the content」式的责任表述",
        ),
        authorship_rule="AI 工具不得列为作者",
        statement_template=(
            "Use of AI tools: The authors used {tool} for {uses}. The authors take "
            "full responsibility for the content of this paper."
        ),
        source_url="https://iclr.cc/public/AuthorGuide",
        access_date="2026-04-09",
    ),
    VenueDisclosureProfile(
        key="neurips",
        name="NeurIPS（会议）",
        aliases=(),
        language="en",
        placement="致谢（Acknowledgements）或参考文献前的单独 “Use of AI Tools” 小节",
        required_elements=(
            "工具名称",
            "已知时的版本",
            "具体任务",
            "作者已审阅全部 AI 生成内容",
        ),
        authorship_rule="AI 工具不得列为作者",
        statement_template=(
            "Use of AI Tools: During the preparation of this manuscript, the authors "
            "used {tool} to assist with {uses}. The authors reviewed all AI-generated "
            "content and take full responsibility for the paper. AI tools were not "
            "listed as authors."
        ),
        source_url="https://neurips.cc/public/EthicsGuidelines",
        access_date="2026-04-09",
    ),
    VenueDisclosureProfile(
        key="acl",
        name="ACL / EMNLP",
        aliases=("emnlp",),
        language="en",
        placement="致谢（Acknowledgements）小节",
        required_elements=(
            "工具名称",
            "AI 生成 / 协助的具体内容或章节",
            "低新颖度生成文本的准确性与引用核查",
        ),
        authorship_rule="生成式 AI 工具不得列为作者；不得把自动改写已有工作冒充原创",
        statement_template=(
            "Use of AI assistance: The authors used {tool} to assist with {uses}, "
            "including writing inputs for {sections}. The authors checked the output "
            "for accuracy and ensured appropriate citations to the source text and "
            "source ideas. The authors remain fully responsible for all submitted "
            "content."
        ),
        source_url=(
            "https://www.aclweb.org/adminwiki/index.php/"
            "ACL_Policy_on_Publication_Ethics"
        ),
        access_date="2026-06-07",
    ),
    VenueDisclosureProfile(
        key="nature",
        name="Nature 系刊（Nature Portfolio）",
        aliases=("nature portfolio", "nature publishing group"),
        language="en",
        placement="Methods 小节（推荐）或致谢（Acknowledgements）；建议同时写入 cover letter",
        required_elements=(
            "工具名称",
            "使用方式",
            "作者已核验并对全部内容负责的声明",
        ),
        authorship_rule="AI 工具不满足作者标准，不得列为作者",
        statement_template=(
            "AI use disclosure: The authors used {tool} for {uses} (affected parts: "
            "{sections}). The authors verified the accuracy of the AI-assisted content "
            "and take full responsibility for the content of this manuscript. AI tools "
            "were not listed as authors."
        ),
        source_url="https://www.nature.com/nature/editorial-policies/ai",
        access_date="2026-04-09",
    ),
    VenueDisclosureProfile(
        key="science",
        name="Science（AAAS）",
        aliases=("aaas",),
        language="en",
        placement="致谢（Acknowledgements，优先）或 Materials and Methods",
        required_elements=(
            "AI 工具名称",
            "受协助的稿件部分",
            "作者已核验全部 AI 生成内容的声明",
        ),
        authorship_rule="AI 工具不得列为作者；所有署名作者须满足 ICMJE 标准",
        statement_template=(
            "AI use disclosure: {tool} was used for {uses} (affected parts: "
            "{sections}). The authors verified the accuracy of all AI-generated "
            "content and take full responsibility for the content."
        ),
        source_url=(
            "https://www.science.org/content/page/"
            "science-journals-editorial-policies"
        ),
        access_date="2026-04-09",
    ),
    VenueDisclosureProfile(
        key="ieee",
        name="IEEE（期刊 / 会议）",
        aliases=(),
        language="en",
        placement="Acknowledgments 小节（IEEE 政策指定位置）",
        required_elements=(
            "使用的 AI 系统名称",
            "受 AI 生成内容影响的具体章节",
            "AI 参与程度的简要说明",
        ),
        authorship_rule="AI 不得列为作者",
        statement_template=(
            "The AI system {tool} was used in the preparation of {sections} of this "
            "article to assist with {uses}. The authors reviewed and revised the "
            "AI-assisted content and take full responsibility for the article."
        ),
        source_url=(
            "https://open.ieee.org/"
            "author-guidelines-for-artificial-intelligence-ai-generated-text/"
        ),
        access_date="2026-05-13",
        policy_note="仅用于编辑与语法润色的使用一般不属于强制披露范围（IEEE 建议披露）。",
    ),
    VenueDisclosureProfile(
        key="elsevier",
        name="Elsevier（含 The Lancet）",
        aliases=("the lancet", "lancet", "elsevier journals"),
        language="en",
        placement=(
            "“Declaration of generative AI and AI-assisted technologies in the "
            "manuscript preparation process” 放在 References 之前；研究过程用 AI 的"
            "须在 Methods 详述"
        ),
        required_elements=(
            "工具 / 服务名称",
            "使用目的与理由",
            "人工监督范围",
            "作者审阅并承担全部责任的确认",
        ),
        authorship_rule="AI 工具不得列为作者或被引作作者",
        statement_template=(
            "Declaration of generative AI and AI-assisted technologies in the "
            "manuscript preparation process: During the preparation of this work, the "
            "authors used {tool} in order to assist with {uses}. After using this "
            "tool/service, the authors reviewed and edited the content as needed and "
            "take full responsibility for the content of the publication."
        ),
        source_url=(
            "https://www.elsevier.com/en-gb/about/policies-and-standards/"
            "generative-ai-policies-for-journals"
        ),
        access_date="2026-08-01",
    ),
    VenueDisclosureProfile(
        key="icmje",
        name="ICMJE（医学期刊通用建议）",
        aliases=("international committee of medical journal editors",),
        language="en",
        placement=(
            "Cover letter 与稿件正文两处：写作辅助 → Acknowledgments；"
            "数据收集 / 分析 / 图表使用 → Methods"
        ),
        required_elements=(
            "是否使用 AI 及使用方式",
            "在何处使用（写作 / 数据 / 图表）",
            "AI 不得列为作者或引作作者；AI 生成内容不得作为原始来源引用",
        ),
        authorship_rule="AI 不得列为作者；AI 生成材料不得作为原始来源引用",
        statement_template=(
            "AI-assisted technologies disclosure: The authors used {tool} for {uses}. "
            "The authors carefully reviewed and edited the AI-assisted content and "
            "take full responsibility for the work. AI-assisted technology was not "
            "listed as an author and no AI-generated material is cited as a primary "
            "source."
        ),
        source_url=(
            "https://www.icmje.org/recommendations/browse/roles-and-"
            "responsibilities/defining-the-role-of-authors-and-contributors.html"
        ),
        access_date="2026-08-01",
    ),
    VenueDisclosureProfile(
        key="jama",
        name="JAMA（JAMA Network）",
        aliases=("jama network", "journal of the american medical association"),
        language="en",
        placement=(
            "Acknowledgment 小节（稿件准备类使用）；研究用 AI 或权利许可说明放 "
            "Methods（或相应图注）"
        ),
        required_elements=(
            "平台 / 工具名称",
            "工具或模型版本（适用时含扩展号）",
            "开发者 / 制造商",
            "使用日期",
            "使用方式与受影响的稿件部分",
            "作者已审阅并确认准确性与内容完整性",
        ),
        authorship_rule="非人类 AI 不具备作者资格",
        statement_template=(
            "AI use disclosure: The authors used {tool} for {uses}, affecting "
            "{sections} of the manuscript. The authors reviewed and confirmed the "
            "accuracy of the AI-generated content and take responsibility for its "
            "integrity. Nonhuman AI technologies do not qualify for authorship."
        ),
        source_url="https://jamanetwork.com/journals/jama/pages/instructions-for-authors",
        access_date="2026-08-01",
    ),
    VenueDisclosureProfile(
        key="bmj",
        name="BMJ（The BMJ）",
        aliases=("the bmj",),
        language="en",
        placement="Acknowledgements / Contributors 部分（声明 AI 使用）；涉及研究过程的使用另在 Methods 详述",
        required_elements=(
            "使用的 AI 技术",
            "为何使用",
            "如何使用",
            "（建议）输入 / 输出摘要与审阅方式作为补充材料",
        ),
        authorship_rule="AI 技术不得列为作者",
        statement_template=(
            "AI use disclosure: The authors used {tool} to assist with {uses}, "
            "affecting {sections} of the manuscript. The authors reviewed and edited "
            "the AI-assisted content and take full responsibility for the content."
        ),
        source_url="https://authors.bmj.com/policies/ai-use/",
        access_date="2026-07-31",
    ),
    VenueDisclosureProfile(
        key="nejm",
        name="NEJM（The New England Journal of Medicine）",
        aliases=("the new england journal of medicine", "new england journal of medicine"),
        language="en",
        placement="投稿时同时写入 cover letter 与稿件正文（按用途放致谢或方法）",
        required_elements=(
            "使用了哪些 AI 辅助技术",
            "该技术生成了什么",
            "作者已仔细审阅并编辑、可确认不存在抄袭的声明",
            "引用材料须完整署名与引用",
        ),
        authorship_rule="AI 辅助技术不得列为作者",
        statement_template=(
            "AI-assisted technologies disclosure: The authors used {tool} for {uses}. "
            "The authors carefully reviewed and edited all AI-produced material and "
            "can assert that it contains no plagiarism; all quoted material is "
            "attributed with full citations. The authors take full responsibility for "
            "the accuracy and integrity of the work."
        ),
        source_url="https://www.nejm.org/about-nejm/editorial-policies",
        access_date="2026-07-31",
    ),
    VenueDisclosureProfile(
        key="plos",
        name="PLOS（PLOS journals）",
        aliases=("plos one",),
        language="en",
        placement="Methods 中的专门部分；文章类型没有 Methods 时放 Acknowledgements",
        required_elements=(
            "工具名称",
            "使用方式",
            "输出如何验证",
            "受 AI 影响的部分",
        ),
        authorship_rule="AI 工具不得列为作者；AI 贡献须明确披露，作者对内容负责",
        statement_template=(
            "AI tools disclosure: {tool} was used for {uses}, affecting {sections}. "
            "The authors validated the AI-assisted outputs and take responsibility for "
            "the accuracy and validity of the content."
        ),
        source_url="https://journals.plos.org/plosone/s/ethical-publishing-practice",
        access_date="2026-08-01",
    ),
    VenueDisclosureProfile(
        key="frontiers",
        name="Frontiers（Frontiers journals）",
        aliases=("frontiers journals",),
        language="en",
        placement=(
            "Acknowledgments（AI 生成正文）；AI 生成或编辑的文字 / 视觉内容如适用"
            "同时写进 Methods"
        ),
        required_elements=(
            "工具名称",
            "版本",
            "模型",
            "来源 / 提供方",
            "内容是 AI 生成还是 AI 编辑",
            "受影响的内容",
        ),
        authorship_rule="生成式 AI 不得列为合作者或作者",
        statement_template=(
            "AI use disclosure: The authors used {tool} for {uses}, affecting "
            "{sections}. The authors reviewed and edited the content as needed and "
            "take full responsibility for the content."
        ),
        source_url=(
            "https://www.frontiersin.org/guidelines/"
            "policies-and-publication-ethics"
        ),
        access_date="2026-08-01",
    ),
    VenueDisclosureProfile(
        key="zhhlzzs",
        name="中华护理杂志社（期刊系列）",
        aliases=("中华护理杂志社",),
        language="zh",
        placement="「材料与方法」（或类似部分）描述 + 正文后、参考文献前的详细说明（两处都需要）",
        required_elements=(
            "生成式 AI 工具 / 服务名称",
            "使用目的",
            "受影响的文本 / 图表 / 代码",
            "作者审查和编辑说明",
            "作者承担全部责任",
        ),
        authorship_rule="生成式 AI 不得列为作者",
        statement_template=(
            "生成式人工智能技术应用声明：本文在准备和撰写过程中，作者使用了{tool}"
            "来辅助{uses}（涉及{sections}）。使用此工具/服务后，作者根据需要对内容"
            "进行了审查和编辑，并对出版物的内容承担全部责任。"
        ),
        source_url="https://www.zhhlzzs.com/CN/news/news795.shtml",
        access_date="2026-08-01",
        policy_note="该规定要求同时给出工具名称与使用目的，并声明作者审查编辑与承担全部责任。",
    ),
    VenueDisclosureProfile(
        key="eyescience",
        name="国际眼科杂志",
        aliases=("international eye science",),
        language="zh",
        placement="投稿时披露（期刊通知未指定正文章节）；涉及数据使用时按数据政策说明",
        required_elements=(
            "工具名称与版本",
            "使用目的",
            "使用范围",
            "生成内容比例",
            "涉及数据时：数据类型与核验状态",
            "涉及临床 / 病例数据时：去标识化措施",
        ),
        authorship_rule="AIGC 工具不得列为作者",
        policy_note="仅限语言润色、文献检索、数据整理等非核心研究环节；涉及数据使用时须说明数据类型与核验状态（临床 / 病例数据须去标识化）。",
        statement_template=(
            "生成式人工智能工具使用声明：本文在写作过程中使用了{tool}，用于{uses}"
            "（涉及{sections}）。作者对生成内容进行了核验与编辑，并对论文内容承担全部责任。"
        ),
        source_url="https://gjyk.ijournals.cn/gjykcn/site/menu/20120104163914001",
        access_date="2026-08-01",
    ),
)


def normalize_venue(raw: Any) -> str:
    """把 key / 名称 / 别名归一化为 canonical venue key；未知 venue 抛 ValueError。"""
    value = str(raw or "").strip().lower()
    if not value:
        raise ValueError("venue 必填")
    for profile in VENUE_PROFILES:
        candidates = (
            (profile.key.lower(), profile.name.lower())
            + tuple(alias.lower() for alias in profile.aliases)
        )
        if value in candidates:
            return profile.key
    supported = "/".join(profile.key for profile in VENUE_PROFILES)
    raise ValueError(f"不支持的 venue: {raw!r}（支持: {supported}）")


def get_venue_profile(venue: Any) -> VenueDisclosureProfile:
    """按 key / 别名取 venue profile；未知 venue 抛 ValueError。"""
    key = normalize_venue(venue)
    for profile in VENUE_PROFILES:
        if profile.key == key:
            return profile
    raise ValueError(f"未知 venue: {venue!r}")  # pragma: no cover


def list_venue_options() -> List[Dict[str, str]]:
    """venue 下拉选项（key / name / language / placement）。"""
    return [
        {
            "key": profile.key,
            "name": profile.name,
            "language": profile.language,
            "placement": profile.placement,
        }
        for profile in VENUE_PROFILES
    ]


def collect_disclosure_uses(
    session: Any, artifacts: Iterable[Any] = ()
) -> Tuple[str, ...]:
    """从写作会话 + 流水线产物派生 AI 使用类别（按 DISCLOSURE_USES 顺序）。"""
    found = set()
    if getattr(session, "outline", None) is not None:
        found.add("outline")
    sections = getattr(session, "sections", ()) or ()
    if any(
        str(getattr(section, "content", "") or "").strip() for section in sections
    ):
        found.add("drafting")
    if getattr(session, "bilingual_abstract", None):
        found.add("bilingual_abstract")
    if getattr(session, "style_profile", None):
        found.add("style_profile")
    kinds = {
        str(getattr(artifact, "kind", "") or "") for artifact in artifacts or ()
    }
    for kind_group, use_key in _ARTIFACT_KIND_USES:
        if kinds.intersection(kind_group):
            found.add(use_key)
    return tuple(use.key for use in DISCLOSURE_USES if use.key in found)


def affected_sections(session: Any, max_items: int = 20) -> Tuple[str, ...]:
    """受影响章节：取写作大纲的节标题（按 ``order`` 排序；无大纲返回空元组）。"""
    outline = getattr(session, "outline", None)
    plans = getattr(outline, "sections", None) if outline is not None else None
    ordered = sorted(
        plans or (), key=lambda plan: getattr(plan, "order", 0) or 0
    )
    titles: List[str] = []
    for plan in ordered:
        title = str(getattr(plan, "title", "") or "").strip()
        if title:
            titles.append(title)
        if len(titles) >= max_items:
            break
    return tuple(titles)


def _format_uses(use_keys: Sequence[str], language: str) -> str:
    labels = [
        _USES_BY_KEY[key].label_zh if language == "zh" else _USES_BY_KEY[key].label_en
        for key in use_keys
        if key in _USES_BY_KEY
    ]
    return ("、" if language == "zh" else ", ").join(labels)


def _format_sections(sections: Sequence[str], language: str) -> str:
    if sections:
        return "、".join(sections) if language == "zh" else ", ".join(sections)
    return "稿件正文" if language == "zh" else "the manuscript"


def render_ai_disclosure(
    use_keys: Sequence[str],
    sections: Sequence[str] = (),
    *,
    venue: Any = "generic",
    tool_name: Optional[str] = None,
) -> Dict[str, Any]:
    """按 venue 模板渲染 AI 使用声明草稿（占位符 {tool} / {uses} / {sections}）。

    ``use_keys`` 必须是已知类别 key（未知 key 抛 ValueError）。空 ``sections`` 时用
    「稿件正文」/ the manuscript 兜底。
    """
    profile = get_venue_profile(venue)
    unknown = [key for key in use_keys if key not in _USES_BY_KEY]
    if unknown:
        raise ValueError("未知的 AI 使用类别: {}".format(", ".join(unknown)))
    language = profile.language
    tool = (tool_name or "").strip()[:MAX_TOOL_NAME_CHARS]
    if not tool:
        tool = DEFAULT_TOOL_NAME_ZH if language == "zh" else DEFAULT_TOOL_NAME_EN
    statement = profile.statement_template
    # 先替换 uses / sections，最后替换 tool（避免 tool_name 里的占位符被二次替换）。
    statement = statement.replace("{uses}", _format_uses(use_keys, language))
    statement = statement.replace("{sections}", _format_sections(sections, language))
    statement = statement.replace("{tool}", tool)
    return {
        "venue": profile.key,
        "venue_name": profile.name,
        "language": language,
        "placement": profile.placement,
        "statement": statement,
        "uses": [
            {
                "key": key,
                "label": (
                    _USES_BY_KEY[key].label_zh
                    if language == "zh"
                    else _USES_BY_KEY[key].label_en
                ),
            }
            for key in use_keys
        ],
        "required_elements": list(profile.required_elements),
        "authorship_rule": profile.authorship_rule,
        "policy_note": profile.policy_note,
        "source_url": profile.source_url,
        "access_date": profile.access_date,
    }


__all__ = [
    "DEFAULT_TOOL_NAME_EN",
    "DEFAULT_TOOL_NAME_ZH",
    "DISCLOSURE_USES",
    "MAX_TOOL_NAME_CHARS",
    "VENUE_PROFILES",
    "DisclosureUse",
    "VenueDisclosureProfile",
    "affected_sections",
    "collect_disclosure_uses",
    "get_venue_profile",
    "list_venue_options",
    "normalize_venue",
    "render_ai_disclosure",
]
