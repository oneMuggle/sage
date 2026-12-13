"""P1-12: read_file 重复读取去重单元测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.domain.tool_policy import ToolPolicy
from backend.tools.file_tool import ReadFileTool

pytestmark = pytest.mark.unit


def _write(path: Path, text: str) -> None:
    """写文件并推进 mtime_ns，确保同秒内两次写入也能被 stat 区分。"""
    path.write_text(text, encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def test_second_identical_read_returns_stub(tmp_path, monkeypatch):
    """同一 run 内重复读取未变化文件 → 短 stub，携带原 total_lines/version。"""
    monkeypatch.delenv("SAGE_READ_DEDUP", raising=False)
    file = tmp_path / "a.txt"
    _write(file, "\n".join(f"line {i}" for i in range(10)))
    tool = ReadFileTool()

    first = tool.execute(str(file))
    assert first.success
    assert "line 9" in first.content["content"]

    second = tool.execute(str(file))
    assert second.success
    assert second.content["deduped"] is True
    assert "重复读取已跳过" in second.content["content"]
    assert second.content["total_lines"] == first.content["total_lines"]
    assert second.content["version"] == first.content["version"]


def test_modified_file_returns_full_content(tmp_path, monkeypatch):
    """文件被修改（mtime/size 变化）→ 去重自然失效。"""
    monkeypatch.delenv("SAGE_READ_DEDUP", raising=False)
    file = tmp_path / "a.txt"
    _write(file, "one\ntwo\n")
    tool = ReadFileTool()
    assert tool.execute(str(file)).success

    _write(file, "one\ntwo\nthree\n")
    again = tool.execute(str(file))
    assert again.success
    assert again.content.get("deduped") is None
    assert "three" in again.content["content"]


def test_different_offset_bypasses_dedup(tmp_path, monkeypatch):
    """不同 offset/limit 视为新读取。"""
    monkeypatch.delenv("SAGE_READ_DEDUP", raising=False)
    file = tmp_path / "a.txt"
    _write(file, "\n".join(f"line {i}" for i in range(30)))
    tool = ReadFileTool()
    assert tool.execute(str(file), offset=1, limit=10).success

    other = tool.execute(str(file), offset=11, limit=10)
    assert other.success
    assert other.content.get("deduped") is None
    assert "line 10" in other.content["content"]


def test_reset_read_dedup_forces_full_read(tmp_path, monkeypatch):
    """reset_read_dedup（压缩后调用）→ 下一次读取回全文。"""
    monkeypatch.delenv("SAGE_READ_DEDUP", raising=False)
    file = tmp_path / "a.txt"
    _write(file, "hello")
    tool = ReadFileTool()
    assert tool.execute(str(file)).success

    tool.reset_read_dedup()
    again = tool.execute(str(file))
    assert again.success
    assert again.content.get("deduped") is None
    assert again.content["content"] == "hello"


def test_env_can_disable_dedup(tmp_path, monkeypatch):
    """SAGE_READ_DEDUP=0 时保持原行为（每次返回全文）。"""
    monkeypatch.setenv("SAGE_READ_DEDUP", "0")
    file = tmp_path / "a.txt"
    _write(file, "hello")
    tool = ReadFileTool()
    assert tool.execute(str(file)).success

    again = tool.execute(str(file))
    assert again.success
    assert again.content.get("deduped") is None
    assert again.content["content"] == "hello"


@pytest.mark.parametrize("value", ["0", "false", "off", "no"])
def test_env_variants_disable_dedup(tmp_path, monkeypatch, value):
    monkeypatch.setenv("SAGE_READ_DEDUP", value)
    file = tmp_path / "a.txt"
    _write(file, "hello")
    tool = ReadFileTool()
    assert tool.execute(str(file)).success
    again = tool.execute(str(file))
    assert again.content.get("deduped") is None


def test_truncated_reads_are_not_deduped(tmp_path, monkeypatch):
    """超过 policy.max_read_bytes 的截断读取不参与去重（原文本来就不完整）。"""
    monkeypatch.delenv("SAGE_READ_DEDUP", raising=False)
    file = tmp_path / "big.txt"
    _write(file, "x" * 5000)
    tool = ReadFileTool(policy=ToolPolicy(max_read_bytes=1000))

    first = tool.execute(str(file))
    assert first.success
    assert first.content["truncated"] is True
    second = tool.execute(str(file))
    assert second.success
    assert second.content.get("deduped") is None
    assert second.content["truncated"] is True


def test_dedup_table_evicts_oldest_entry(tmp_path, monkeypatch):
    """超过 _READ_DEDUP_MAX_ENTRIES 时按插入序淘汰最旧项（fail-open）。"""
    import backend.tools.file_tool as ft

    monkeypatch.delenv("SAGE_READ_DEDUP", raising=False)
    monkeypatch.setattr(ft, "_READ_DEDUP_MAX_ENTRIES", 2)
    tool = ReadFileTool()
    paths = []
    for i in range(3):
        p = tmp_path / f"f{i}.txt"
        _write(p, f"content {i}")
        paths.append(p)
        assert tool.execute(str(p)).success

    evicted = tool.execute(str(paths[0]))
    assert evicted.content.get("deduped") is None
    assert evicted.content["content"] == "content 0"

    recent = tool.execute(str(paths[2]))
    assert recent.content.get("deduped") is True
