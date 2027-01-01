# ruff: noqa: UP006, UP007, UP035, UP045
"""router 单元测试：3 个 POST 端点的状态码与错误映射。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.soft_copyright.router import PREFIX, create_soft_copyright_router


def _make_project(root: Path) -> Path:
    (root / "pkg").mkdir(parents=True)
    (root / "README.md").write_text("# 示例软件\n\n用于测试。\n", encoding="utf-8")
    (root / "pkg" / "app.py").write_text(
        '"""示例模块。"""\ndef main():\n    return 42\n', encoding="utf-8"
    )
    return root


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_soft_copyright_router())
    return TestClient(app)


def test_scan_endpoint_returns_stats_and_facts(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")

    resp = client.post(f"{PREFIX}/scan", json={"workspace_path": str(ws)})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["stats"]["file_count"] == 1
    assert body["facts"]["software_name"] == "项目"


def test_scan_endpoint_rejects_bad_workspace_and_sub_dir(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")

    resp = client.post(
        f"{PREFIX}/scan", json={"workspace_path": str(tmp_path / "不存在")}
    )
    assert resp.status_code == 400

    resp = client.post(
        f"{PREFIX}/scan", json={"workspace_path": str(ws), "sub_dir": ".."}
    )
    assert resp.status_code == 400


def test_generate_endpoint_creates_documents_and_conflict(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")
    payload = {
        "workspace_path": str(ws),
        "software_name": "示例软件",
        "version": "V1.0",
    }

    resp = client.post(f"{PREFIX}/generate", json=payload)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert Path(body["source"]).exists()
    assert Path(body["manual"]).exists()
    assert body["stats"]["selected_lines"] == 3
    assert isinstance(body["warnings"], list)

    resp = client.post(f"{PREFIX}/generate", json=payload)
    assert resp.status_code == 409

    resp = client.post(f"{PREFIX}/generate", json={**payload, "overwrite": True})
    assert resp.status_code == 200, resp.text


def test_generate_endpoint_validates_request_body(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")
    base = {"workspace_path": str(ws), "software_name": "示例软件"}

    resp = client.post(f"{PREFIX}/generate", json={"workspace_path": str(ws)})
    assert resp.status_code == 422

    resp = client.post(
        f"{PREFIX}/generate", json={**base, "unexpected_field": 1}
    )
    assert resp.status_code == 422

    resp = client.post(f"{PREFIX}/generate", json={**base, "lines_per_page": 0})
    assert resp.status_code == 422


def test_generate_endpoint_maps_invalid_blocks_to_400(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")

    resp = client.post(
        f"{PREFIX}/generate",
        json={
            "workspace_path": str(ws),
            "software_name": "示例软件",
            "blocks": [{"kind": "h9", "text": "未知"}],
        },
    )

    assert resp.status_code == 400
    assert "kind" in resp.json()["detail"]


def test_generate_endpoint_source_only(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")

    resp = client.post(
        f"{PREFIX}/generate",
        json={
            "workspace_path": str(ws),
            "software_name": "示例软件",
            "include_source": False,
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["source"] is None
    assert Path(body["manual"]).exists()


def test_manual_generate_endpoint(client: TestClient, tmp_path: Path) -> None:
    ws = _make_project(tmp_path / "项目")

    resp = client.post(
        f"{PREFIX}/manual/generate",
        json={
            "workspace_path": str(ws),
            "software_name": "示例软件",
            "version": "V1.0",
            "blocks": [{"kind": "h1", "text": "自定义章节"}],
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert Path(body["manual"]).exists()
    assert isinstance(body["warnings"], list)


def test_manual_generate_endpoint_maps_errors(
    client: TestClient, tmp_path: Path
) -> None:
    ws = _make_project(tmp_path / "项目")

    resp = client.post(
        f"{PREFIX}/manual/generate",
        json={"workspace_path": str(ws), "software_name": "  "},
    )
    assert resp.status_code == 400

    resp = client.post(
        f"{PREFIX}/manual/generate",
        json={
            "workspace_path": str(ws),
            "software_name": "示例软件",
            "output_dir": "../外泄",
        },
    )
    assert resp.status_code == 400
