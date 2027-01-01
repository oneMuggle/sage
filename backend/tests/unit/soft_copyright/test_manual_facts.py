# ruff: noqa: UP006, UP007, UP035, UP045
"""manual_facts 单元测试：事实提取各通道 + 缺失警告 + 覆盖/截断。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.soft_copyright.manual_facts import (
    MAX_DEPENDENCIES,
    ModuleFact,
    extract_project_facts,
    facts_to_dict,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _sample_project(root: Path) -> Path:
    _write(
        root / "README.md",
        "# Demo App\n\n这是一个用于单元测试的示例项目。\n\n- 功能 A\n- 功能 B\n",
    )
    _write(
        root / "requirements.txt",
        "# deps\nrequests>=2.31\nnumpy==1.26.0  # 数值计算\n-e .\n--index-url https://x\n",
    )
    _write(root / "main.py", '"""主入口模块。"""\nprint("hi")\n')
    _write(root / "pkg" / "core.py", '"""核心处理逻辑。"""\nx = 1\n')
    _write(root / "pkg" / "plain.py", "y = 2\n")
    return root


def test_extract_project_facts_fields(tmp_path: Path) -> None:
    root = _sample_project(tmp_path / "demo-app")

    facts = extract_project_facts(root)

    assert facts.software_name == "demo-app"
    assert facts.version == ""
    assert "这是一个用于单元测试的示例项目。" in facts.readme_excerpt
    assert not facts.readme_excerpt.startswith("#")
    assert facts.entry_points == ["main.py"]
    assert facts.dependencies == ["requests>=2.31", "numpy==1.26.0"]
    assert facts.modules == [
        ModuleFact(rel_path="main.py", docstring="主入口模块。"),
        ModuleFact(rel_path="pkg/core.py", docstring="核心处理逻辑。"),
    ]
    assert facts.extensions == ["py"]
    assert facts.file_count == 3
    assert facts.line_count == 5
    assert facts.warnings == []


def test_software_name_and_version_overrides(tmp_path: Path) -> None:
    root = _sample_project(tmp_path / "demo-app")

    facts = extract_project_facts(root, software_name=" 甲系统 ", version=" V9.9 ")

    assert facts.software_name == "甲系统"
    assert facts.version == "V9.9"


def test_detects_pyproject_version_and_dependencies(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    _write(
        root / "pyproject.toml",
        '[project]\nname = "x"\nversion = "1.2.3"\n'
        'dependencies = ["fastapi>=0.1", "pydantic"]\n\n'
        '[project.scripts]\nmycli = "x.cli:main"\n',
    )
    _write(root / "cli.py", "x = 1\n")

    facts = extract_project_facts(root)

    assert facts.version == "1.2.3"
    assert "fastapi>=0.1" in facts.dependencies
    assert "pydantic" in facts.dependencies
    assert "mycli" in facts.entry_points
    assert "cli.py" in facts.entry_points


def test_detects_package_json_version_main_bin_deps(tmp_path: Path) -> None:
    root = tmp_path / "webapp"
    _write(
        root / "package.json",
        json.dumps(
            {
                "version": "2.0.0",
                "main": "index.js",
                "bin": {"demo": "bin/demo.js"},
                "dependencies": {"left-pad": "^1.3.0"},
            }
        ),
    )
    _write(root / "index.js", "// hi\n")

    facts = extract_project_facts(root, extensions=("js",))

    assert facts.version == "2.0.0"
    assert "main: index.js" in facts.entry_points
    assert "bin: demo" in facts.entry_points
    assert "left-pad@^1.3.0" in facts.dependencies
    assert facts.modules == []
    assert any("docstring" in warning for warning in facts.warnings)


def test_missing_readme_and_fact_warnings(tmp_path: Path) -> None:
    root = tmp_path / "bare"
    _write(root / "only.py", "z = 3\n")

    facts = extract_project_facts(root)

    assert facts.readme_excerpt == ""
    assert facts.dependencies == []
    assert facts.modules == []
    joined = "\n".join(facts.warnings)
    assert "README" in joined
    assert "依赖清单" in joined
    assert "docstring" in joined
    assert "入口" in joined


def test_syntax_error_module_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / "broken"
    _write(root / "bad.py", "def broken(:\n")
    _write(root / "good.py", '"""正常模块。"""\na = 1\n')

    facts = extract_project_facts(root)

    assert facts.modules == [ModuleFact(rel_path="good.py", docstring="正常模块。")]


def test_readme_excerpt_truncates(tmp_path: Path) -> None:
    root = tmp_path / "long"
    _write(root / "README.md", "0123456789ABCDEF\n")
    _write(root / "main.py", "x = 1\n")

    facts = extract_project_facts(root, readme_max_chars=10)

    assert facts.readme_excerpt == "0123456789……"


def test_module_docstring_truncates_to_single_line(tmp_path: Path) -> None:
    root = tmp_path / "docstring"
    long_line = "说" * 200
    _write(root / "big.py", f'"""{long_line}\n\n第二段。"""\na = 1\n')
    _write(root / "multi.py", '"""首行。\n\n其余细节。"""\nb = 2\n')

    facts = extract_project_facts(root)

    docstrings = {module.rel_path: module.docstring for module in facts.modules}
    assert len(docstrings["big.py"]) == 120
    assert docstrings["big.py"].endswith("…")
    assert docstrings["multi.py"] == "首行。"


def test_dependency_list_is_capped_with_warning(tmp_path: Path) -> None:
    root = tmp_path / "manydeps"
    lines = "\n".join(f"pkg{i}" for i in range(MAX_DEPENDENCIES + 5))
    _write(root / "requirements.txt", lines + "\n")
    _write(root / "main.py", "x = 1\n")

    facts = extract_project_facts(root)

    assert len(facts.dependencies) == MAX_DEPENDENCIES
    assert any(str(MAX_DEPENDENCIES) in warning for warning in facts.warnings)


def test_module_count_is_capped(tmp_path: Path) -> None:
    root = tmp_path / "manymods"
    for index in range(4):
        _write(root / f"m{index}.py", f'"""模块 {index}。"""\nx = {index}\n')

    facts = extract_project_facts(root, max_modules=2)

    assert [module.rel_path for module in facts.modules] == ["m0.py", "m1.py"]


def test_facts_to_dict_is_json_serializable(tmp_path: Path) -> None:
    root = _sample_project(tmp_path / "demo-app")

    payload = facts_to_dict(extract_project_facts(root))

    json.dumps(payload)
    assert payload["software_name"] == "demo-app"
    assert payload["file_count"] == 3
    assert payload["modules"][0] == {"rel_path": "main.py", "docstring": "主入口模块。"}


def test_missing_root_raises_value_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="扫描根目录"):
        extract_project_facts(tmp_path / "not_there")
