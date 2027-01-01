# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— 项目事实提取（manual_facts）。

从代码目录确定性提取用户说明书草稿所需的事实：README 摘要、入口点、
依赖清单、模块 docstring、代码量统计。全部基于文件读取与 AST 解析，
不调用 LLM；事实缺失时以 ``warnings`` 显式上报，由上层提示人工审阅。
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .source_collector import collect_source_lines

README_CANDIDATES = ("readme.md", "readme.rst", "readme.txt", "readme")
COMMON_ENTRY_FILES = ("main.py", "app.py", "cli.py", "manage.py", "__main__.py")
MAX_README_CHARS = 600
MAX_MODULES = 30
MAX_DEPENDENCIES = 40
MAX_DOCSTRING_CHARS = 120

_VERSION_RE = re.compile(r"^\s*version\s*=\s*[\"']([^\"']+)[\"']", re.MULTILINE)
_DEP_START_RE = re.compile(r"dependencies\s*=\s*\[")
_QUOTED_RE = re.compile(r"[\"']([^\"']+)[\"']")
_SCRIPT_LINE_RE = re.compile(r"^([A-Za-z0-9_.\-]+)\s*=")


@dataclass
class ModuleFact:
    """单个源文件的模块级 docstring 摘要。"""

    rel_path: str
    docstring: str


@dataclass
class ProjectFacts:
    """说明书草稿的事实底座（全部字段为确定性提取结果）。"""

    software_name: str
    version: str = ""
    readme_excerpt: str = ""
    entry_points: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    modules: List[ModuleFact] = field(default_factory=list)
    extensions: List[str] = field(default_factory=list)
    file_count: int = 0
    line_count: int = 0
    warnings: List[str] = field(default_factory=list)


def _decode_bytes(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def _read_text(path: Path) -> Optional[str]:
    try:
        return _decode_bytes(path.read_bytes())
    except OSError:
        return None


def _read_readme_excerpt(root: Path, max_chars: int) -> Tuple[str, Optional[str]]:
    """返回 (README 摘要, 警告或 None)。"""
    files: Dict[str, Path] = {}
    try:
        for entry in root.iterdir():
            if entry.is_file():
                files[entry.name.lower()] = entry
    except OSError:
        pass
    readme_path: Optional[Path] = None
    for candidate in README_CANDIDATES:
        if candidate in files:
            readme_path = files[candidate]
            break
    if readme_path is None:
        return "", "未找到 README 文件，开发背景将使用通用表述"

    readme_text = _read_text(readme_path)
    if readme_text is None:
        return "", f"README 文件无法读取：{readme_path.name}"
    pieces: List[str] = []
    for raw in readme_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("```"):
            continue
        pieces.append(line)
    joined = " ".join(pieces)
    if len(joined) > max_chars:
        return joined[:max_chars] + "……", None
    return joined, None


def _detect_version(root: Path, warnings: List[str]) -> str:
    """从 pyproject.toml / package.json 检测项目版本号（找不到返回空串）。"""
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        pyproject_text = _read_text(pyproject)
        if pyproject_text is None:
            warnings.append("pyproject.toml 无法读取，未检测出版本号")
        else:
            match = _VERSION_RE.search(pyproject_text)
            if match:
                return match.group(1).strip()
    package_json = root / "package.json"
    if package_json.is_file():
        package_text = _read_text(package_json)
        if package_text is None:
            warnings.append("package.json 无法读取，未检测出版本号")
            return ""
        try:
            data = json.loads(package_text)
        except (ValueError, TypeError):
            warnings.append("package.json 解析失败，未检测出版本号")
            return ""
        if isinstance(data, dict) and isinstance(data.get("version"), str):
            return data["version"].strip()
    return ""


def _extract_pyproject_scripts(text: str) -> List[str]:
    """提取 [project.scripts] / [tool.poetry.scripts] 段下的命令名。"""
    names: List[str] = []
    in_section = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_section = line in ("[project.scripts]", "[tool.poetry.scripts]")
            continue
        if in_section and line and not line.startswith("#"):
            match = _SCRIPT_LINE_RE.match(line)
            if match:
                names.append(match.group(1))
    return names


def _extract_entry_points(root: Path, warnings: List[str]) -> List[str]:
    entries: List[str] = []

    def _add(value: str) -> None:
        if value and value not in entries:
            entries.append(value)

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        for name in _extract_pyproject_scripts(_read_text(pyproject) or ""):
            _add(name)

    package_json = root / "package.json"
    if package_json.is_file():
        try:
            data = json.loads(_read_text(package_json) or "")
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            main = data.get("main")
            if isinstance(main, str):
                _add("main: " + main)
            bin_value = data.get("bin")
            if isinstance(bin_value, str):
                _add("bin: " + bin_value)
            elif isinstance(bin_value, dict):
                for name in bin_value:
                    _add("bin: " + str(name))

    for name in COMMON_ENTRY_FILES:
        if (root / name).is_file():
            _add(name)

    if not entries:
        warnings.append("未检测到入口文件，安装步骤将使用通用表述")
    return entries


def _parse_requirements(text: str) -> List[str]:
    deps: List[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        deps.append(line)
    return deps


def _iter_dependency_blocks(text: str) -> List[str]:
    """提取 ``dependencies = [...]`` 的方括号内容块（括号配对，支持嵌套）。"""
    blocks: List[str] = []
    for match in _DEP_START_RE.finditer(text):
        depth = 1
        start = match.end()
        for index in range(start, len(text)):
            char = text[index]
            if char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    blocks.append(text[start:index])
                    break
    return blocks


def _extract_dependencies(root: Path, warnings: List[str]) -> List[str]:
    deps: List[str] = []

    def _add(value: str) -> None:
        value = value.strip()
        if value and value not in deps:
            deps.append(value)

    requirements = root / "requirements.txt"
    if requirements.is_file():
        for dep in _parse_requirements(_read_text(requirements) or ""):
            _add(dep)

    package_json = root / "package.json"
    if package_json.is_file():
        try:
            data = json.loads(_read_text(package_json) or "")
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            for section in ("dependencies", "devDependencies"):
                mapping = data.get(section)
                if isinstance(mapping, dict):
                    for name, version in mapping.items():
                        _add(str(name) + "@" + str(version))

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        text = _read_text(pyproject) or ""
        for block in _iter_dependency_blocks(text):
            for dep in _QUOTED_RE.findall(block):
                _add(dep)

    if not deps:
        warnings.append("未检测到依赖清单，安装步骤将使用通用表述")
        return deps
    if len(deps) > MAX_DEPENDENCIES:
        warnings.append(f"依赖数量超过 {MAX_DEPENDENCIES} 条，仅保留前 {MAX_DEPENDENCIES} 条")
        deps = deps[:MAX_DEPENDENCIES]
    return deps


def _module_docstring(path: Path) -> str:
    """解析 .py 文件的模块级 docstring 首行（无则返回空串）。"""
    try:
        tree = ast.parse(_decode_bytes(path.read_bytes()))
    except (OSError, SyntaxError, ValueError):
        return ""
    doc = ast.get_docstring(tree)
    if not doc:
        return ""
    first_line = doc.splitlines()[0].strip()
    if len(first_line) > MAX_DOCSTRING_CHARS:
        return first_line[: MAX_DOCSTRING_CHARS - 1] + "…"
    return first_line


def _extract_modules(
    root: Path,
    rel_paths: Sequence[str],
    max_modules: int,
    warnings: List[str],
) -> List[ModuleFact]:
    modules: List[ModuleFact] = []
    for rel_path in rel_paths:
        if not rel_path.endswith(".py"):
            continue
        docstring = _module_docstring(root / rel_path)
        if not docstring:
            continue
        modules.append(ModuleFact(rel_path=rel_path, docstring=docstring))
        if len(modules) >= max_modules:
            break
    if not modules:
        warnings.append("未提取到模块 docstring，软件功能章节将使用通用表述")
    return modules


def extract_project_facts(
    root: Path,
    *,
    software_name: Optional[str] = None,
    version: Optional[str] = None,
    extensions: Optional[Sequence[str]] = None,
    readme_max_chars: int = MAX_README_CHARS,
    max_modules: int = MAX_MODULES,
) -> ProjectFacts:
    """从代码目录提取说明书草稿事实。

    Raises:
        ValueError: ``root`` 不存在或不是目录（由 source_collector 抛出）。
    """
    root = Path(root)
    warnings: List[str] = []
    collected = collect_source_lines(root, extensions=extensions)
    warnings.extend(collected.warnings)

    name = (software_name or "").strip() or root.resolve().name
    ver = (version or "").strip() or _detect_version(root, warnings)

    readme_excerpt, readme_warning = _read_readme_excerpt(root, readme_max_chars)
    if readme_warning:
        warnings.append(readme_warning)

    entry_points = _extract_entry_points(root, warnings)
    dependencies = _extract_dependencies(root, warnings)
    modules = _extract_modules(
        root, [info.rel_path for info in collected.files], max_modules, warnings
    )

    observed = []
    for info in collected.files:
        suffix = Path(info.rel_path).suffix.lstrip(".").lower()
        if suffix and suffix not in observed:
            observed.append(suffix)

    return ProjectFacts(
        software_name=name,
        version=ver,
        readme_excerpt=readme_excerpt,
        entry_points=entry_points,
        dependencies=dependencies,
        modules=modules,
        extensions=observed,
        file_count=collected.file_count,
        line_count=collected.line_count,
        warnings=warnings,
    )


def facts_to_dict(facts: ProjectFacts) -> Dict[str, Any]:
    """序列化事实对象（REST / 工具响应共用）。"""
    return {
        "software_name": facts.software_name,
        "version": facts.version,
        "readme_excerpt": facts.readme_excerpt,
        "entry_points": list(facts.entry_points),
        "dependencies": list(facts.dependencies),
        "modules": [
            {"rel_path": module.rel_path, "docstring": module.docstring}
            for module in facts.modules
        ],
        "extensions": list(facts.extensions),
        "file_count": facts.file_count,
        "line_count": facts.line_count,
        "warnings": list(facts.warnings),
    }


__all__ = [
    "MAX_DEPENDENCIES",
    "MAX_MODULES",
    "ModuleFact",
    "ProjectFacts",
    "extract_project_facts",
    "facts_to_dict",
]
