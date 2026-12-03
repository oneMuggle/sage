"""Task 6：corpus-summary CLI 子命令。

覆盖：
- ``backend.literature.cli --help`` 输出含 ``corpus-summary``
- 子命令能读取真实运行目录并输出 JSON 摘要
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.unit


def test_corpus_summary_help_listed(capsys: pytest.CaptureFixture[str]) -> None:
    from backend.literature.cli import main

    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    assert "corpus-summary" in capsys.readouterr().out


def test_corpus_summary_emits_json(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    from backend.literature.cli import main
    from backend.literature.run_store import create_run, record_papers, write_json

    run = create_run(tmp_path / "runs", "综述", "demo", run_id="r1")
    record_papers(
        run,
        [
            {
                "paper_key": "p1",
                "title": "示例论文",
                "authors": ["张三"],
                "year": "2024",
                "source_site": "demo",
                "source_query": "机器学习 综述",
            }
        ],
    )
    (run.run_dir / "query_log.jsonl").write_text(
        json.dumps(
            {
                "query": "机器学习 综述",
                "site_id": "demo",
                "result_count": 3,
                "note": None,
                "transport": "browser",
                "fallback_reason": "",
                "backend_id": "",
                "at": "2026-12-03T09:30:00+00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    write_json(run.run_dir / "scope.json", {"answer": "聚焦大模型综述"})

    code = main(["corpus-summary", "--run-dir", str(run.run_dir)])
    assert code == 0

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is True
    assert len(payload["corpus"]) == 1
    assert payload["corpus"][0]["paper_key"] == "p1"
    assert payload["scope_answer"] == "聚焦大模型综述"
