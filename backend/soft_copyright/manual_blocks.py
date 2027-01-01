# ruff: noqa: UP006, UP007, UP035, UP038, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""软著材料 —— 说明书块模型与五章草稿生成（manual_blocks）。

块模型与参考内容模型（content_manual.py）一致：``("h1"|"h2"|"b"|"p", text)``。
``build_draft_blocks`` 依据 ``ProjectFacts`` 确定性生成五章草稿
（引言 / 系统概述 / 系统安装 / 软件功能 / 技术支持），事实不足处使用
中性通用表述；调用方可用 ``blocks`` 入参整体覆盖（LLM 充实内容的路径）。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, List, Sequence, Tuple

from .manual_facts import ProjectFacts
from .source_collector import strip_xml_illegal_chars

BLOCK_KINDS = ("h1", "h2", "b", "p")
MAX_BLOCKS = 5000
MAX_BLOCK_CHARS = 10000
MAX_TOTAL_CHARS = 2_000_000

LANGUAGE_BY_EXT: Dict[str, str] = {
    "py": "Python",
    "js": "JavaScript",
    "jsx": "JavaScript",
    "ts": "TypeScript",
    "tsx": "TypeScript",
    "java": "Java",
    "go": "Go",
    "c": "C",
    "h": "C",
    "cpp": "C++",
    "cc": "C++",
    "cs": "C#",
    "rb": "Ruby",
    "php": "PHP",
    "rs": "Rust",
    "kt": "Kotlin",
    "swift": "Swift",
    "sh": "Shell",
}


def normalize_blocks(blocks: Sequence[Any]) -> List[Tuple[str, str]]:
    """校验并归一化外部传入的块序列（dict ``{kind, text}`` 或二元组）。

    Raises:
        ValueError: 数量超上限、类型未知、文本为空或超长、格式无效。
    """
    if len(blocks) > MAX_BLOCKS:
        raise ValueError(f"blocks 数量超过上限 {MAX_BLOCKS}")
    normalized: List[Tuple[str, str]] = []
    total_chars = 0
    for index, item in enumerate(blocks):
        if isinstance(item, Mapping):
            kind = item.get("kind")
            text = item.get("text")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            kind, text = item
        else:
            raise ValueError(f"blocks[{index}] 格式无效：需为 {{kind, text}} 或 (kind, text)")
        if kind not in BLOCK_KINDS:
            raise ValueError(f"blocks[{index}].kind 无效：{kind!r}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"blocks[{index}].text 不能为空")
        text = strip_xml_illegal_chars(text)
        if not text.strip():
            raise ValueError(f"blocks[{index}].text 不能为空")
        if len(text) > MAX_BLOCK_CHARS:
            raise ValueError(f"blocks[{index}].text 超过 {MAX_BLOCK_CHARS} 字符")
        total_chars += len(text)
        if total_chars > MAX_TOTAL_CHARS:
            raise ValueError(f"blocks 总字符数超过上限 {MAX_TOTAL_CHARS}")
        normalized.append((kind, text))
    return normalized


def _language_names(extensions: Sequence[str]) -> List[str]:
    names: List[str] = []
    for ext in extensions:
        name = LANGUAGE_BY_EXT.get(ext.lower())
        if name and name not in names:
            names.append(name)
    return names


def _full_name(facts: ProjectFacts) -> str:
    return facts.software_name + facts.version


def _join(items: Sequence[str], sep: str = "、") -> str:
    return sep.join(items)


def build_draft_blocks(facts: ProjectFacts) -> List[Tuple[str, str]]:
    """依据项目事实生成五章说明书草稿（确定性、无 LLM）。"""
    blocking: List[Tuple[str, str]] = []
    full_name = _full_name(facts)

    # 1、引言
    blocking.append(("h1", "1、引言"))
    blocking.append(("h2", "1.1 编写目的"))
    blocking.append(
        (
            "p",
            f"本文档是《{full_name}》（以下简称“本系统”或“系统”）的用户说明书，"
            "旨在向用户完整说明本系统的功能定位、运行环境、安装配置方法以及各项"
            "功能模块的使用方式。文档面向本系统的最终使用者、部署人员与维护人员，"
            "帮助读者快速完成安装、配置并熟练使用系统提供的各项功能。",
        )
    )
    blocking.append(
        (
            "p",
            "本文档按照软件用户文档的编写规范组织内容，依次介绍编写目的、开发背景、"
            "术语定义、系统概述、系统安装、软件功能和技术支持，力求结构清晰、描述"
            "准确，使读者可以依据本文档独立完成系统的安装与主要功能的使用。",
        )
    )
    blocking.append(("h2", "1.2 开发背景"))
    if facts.readme_excerpt:
        blocking.append(
            ("p", "根据项目说明文档，本系统的基本情况如下：" + facts.readme_excerpt)
        )
    else:
        blocking.append(
            (
                "p",
                "本系统为针对实际业务场景开发的软件系统，其开发目标是通过信息化手段"
                "提高相关工作的效率与质量。本节内容可在提交前依据项目的实际立项"
                "背景进一步补充完善。",
            )
        )
    blocking.append(("h2", "1.3 定义"))
    blocking.append(("p", f"本系统：指《{full_name}》，即本文档所说明的软件系统。"))
    blocking.append(
        ("p", "模块：指本系统按功能划分的程序单元，各模块之间通过明确的接口进行协作。")
    )
    blocking.append(("p", "入口点：指本系统启动时首先执行的程序文件或命令。"))

    # 2、系统概述
    blocking.append(("h1", "2、系统概述"))
    blocking.append(("h2", "2.1 系统用途"))
    blocking.append(
        (
            "p",
            f"本系统是一套名为《{full_name}》的软件系统，围绕项目的核心业务需求设计"
            "实现，提供完整的功能模块与配套文档，可用于实际工作场景中相关任务的"
            "执行与处理。",
        )
    )
    blocking.append(("h2", "2.2 系统功能及特点"))
    blocking.append(("b", "1）功能模块化"))
    blocking.append(
        (
            "p",
            "系统按功能划分为若干独立模块，各模块职责清晰、接口明确，便于理解、"
            "扩展与维护。",
        )
    )
    blocking.append(("b", "2）结构清晰"))
    blocking.append(
        (
            "p",
            "系统代码组织规范，源文件与功能模块一一对应，并配套本文档与源程序文档"
            "完整说明系统的实现与使用。",
        )
    )
    blocking.append(("b", "3）易于部署"))
    blocking.append(
        (
            "p",
            "系统依赖明确，安装步骤简洁，可在常见计算机环境中快速部署使用。",
        )
    )
    blocking.append(("h2", "2.3 编程语言"))
    language_names = _language_names(facts.extensions)
    if language_names:
        language_phrase = "本系统主要采用 " + _join(language_names) + " 语言开发"
    else:
        language_phrase = "本系统主要采用多种编程语言开发"
    blocking.append(
        (
            "p",
            f"{language_phrase}，源程序共 {facts.file_count} 个"
            f"文件、{facts.line_count} 行代码。",
        )
    )
    if facts.entry_points:
        blocking.append(("p", "系统的入口点为：" + _join(facts.entry_points) + "。"))

    # 3、系统安装
    blocking.append(("h1", "3、系统安装"))
    blocking.append(("h2", "3.1 运行环境"))
    blocking.append(
        (
            "p",
            f"{language_phrase}（共 {facts.file_count} 个源文件、"
            f"{facts.line_count} 行代码），运行环境需安装相应的语言运行时与系统"
            "依赖库，操作系统支持 Windows 与 Linux 平台。",
        )
    )
    blocking.append(("h2", "3.2 安装步骤"))
    if facts.dependencies:
        blocking.append(
            ("p", "本系统运行所需的主要依赖包括：" + _join(facts.dependencies) + "。")
        )
    blocking.append(("b", "1）准备运行环境"))
    blocking.append(
        ("p", "安装操作系统与相应的语言运行时，确认运行环境可正常访问软件依赖源。")
    )
    blocking.append(("b", "2）获取程序文件"))
    blocking.append(("p", "将本系统的全部源程序与配套文件复制到本地目标目录。"))
    blocking.append(("b", "3）安装依赖"))
    if facts.dependencies:
        blocking.append(
            (
                "p",
                "按照依赖清单安装所需的第三方库（Python 项目可执行 pip install -r "
                "requirements.txt 安装依赖）。",
            )
        )
    else:
        blocking.append(("p", "按照项目说明安装所需的第三方库与系统组件。"))
    blocking.append(("b", "4）启动系统"))
    if facts.entry_points:
        blocking.append(("p", f"执行入口 {facts.entry_points[0]} 启动系统。"))
    else:
        blocking.append(("p", "按项目的入口说明执行相应命令启动系统。"))

    # 4、软件功能
    blocking.append(("h1", "4、软件功能"))
    if facts.modules:
        blocking.append(
            ("p", f"本系统按功能划分为以下 {len(facts.modules)} 个主要模块：")
        )
        for index, module in enumerate(facts.modules, start=1):
            blocking.append(("h2", f"4.{index} {module.rel_path}"))
            blocking.append(("p", module.docstring))
    else:
        blocking.append(
            (
                "p",
                "本系统包含多个功能模块，各模块的具体功能与实现细节详见源程序文档"
                "及相关技术文档。",
            )
        )

    # 5、技术支持
    blocking.append(("h1", "5、技术支持"))
    blocking.append(
        (
            "p",
            "系统使用过程中如遇问题，可先查阅本文档与相关技术文档；仍无法解决的，"
            "可通过项目维护渠道联系技术支持人员。",
        )
    )
    blocking.append(
        (
            "p",
            "为便于问题定位，反馈问题时请提供软件版本、操作系统版本、问题现象描述"
            "与相关操作步骤等信息。",
        )
    )
    return [(kind, strip_xml_illegal_chars(text)) for kind, text in blocking]


__all__ = [
    "BLOCK_KINDS",
    "LANGUAGE_BY_EXT",
    "MAX_BLOCK_CHARS",
    "MAX_BLOCKS",
    "MAX_TOTAL_CHARS",
    "build_draft_blocks",
    "normalize_blocks",
]
