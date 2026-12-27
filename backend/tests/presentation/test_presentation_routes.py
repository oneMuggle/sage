"""Presentation 路由测试 —— 通过 FastAPI TestClient 打真实挂载的路由。

认证由 conftest 的 autouse fixture 注入 X-Sage-Local-Authorization 请求头；
这里只 monkeypatch 模块级 `_service`，避免真的触发子进程。
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from backend.api import presentation_routes as routes
from backend.main import app
from backend.services.ppt_master_adapter import MotionOptions, PptMasterEnvError
from backend.services.presentation_service import PresentationInputError, RenderResult
from backend.services.presentation_template_registry import TemplateEntry

_PREFIX = "/api/v1/presentation"


def _template(kind: str, template_id: str) -> TemplateEntry:
    return TemplateEntry(
        kind=kind,
        template_id=template_id,
        name=template_id,
        summary=f"{template_id} 摘要",
        primary_color="#123456",
        canvas_format="16:9",
        page_count=None,
        page_types=("cover",),
        root_path=f"/fake/templates/{kind}s/{template_id}",
    )


class FakeService:
    def __init__(
        self,
        result: Optional[RenderResult] = None,
        render_error: Optional[Exception] = None,
        env_error: Optional[Exception] = None,
    ) -> None:
        self._result = result or RenderResult(success=True, quality_passed=True)
        self._render_error = render_error
        self._env_error = env_error
        self.render_svgs_calls: List[Tuple[List[str], Path, List[Path], object]] = []
        self.render_project_calls: List[Tuple[Path, Path, List[Path]]] = []
        self.convert_document_calls: List[Tuple[Path, Path, str]] = []
        self._convert_document_result: Optional[dict] = None
        self._convert_document_error: Optional[Exception] = None

    def check_environment(self) -> dict:
        if self._env_error is not None:
            raise self._env_error
        return {
            "skill_root": "/fake/skill",
            "python": "/fake/python",
            "narration_ready": True,
            "tts_providers": {"edge": True, "openai": False},
        }

    def render_from_svgs(
        self, svg_slides, output_path: Path, template_roots=(), motion=None, narration=None
    ) -> RenderResult:
        if self._render_error is not None:
            raise self._render_error
        self.render_svgs_calls.append(
            (list(svg_slides), Path(output_path), [Path(r) for r in template_roots], motion, narration)
        )
        return self._result

    def render_project(
        self, project_dir: Path, output_path: Path, template_roots=()
    ) -> RenderResult:
        if self._render_error is not None:
            raise self._render_error
        self.render_project_calls.append(
            (Path(project_dir), Path(output_path), [Path(r) for r in template_roots])
        )
        return self._result

    def convert_document(
        self, workspace_path: Path, source_path: Path, *, source_type: str = "auto"
    ) -> dict:
        if self._convert_document_error is not None:
            raise self._convert_document_error
        self.convert_document_calls.append(
            (Path(workspace_path), Path(source_path), source_type)
        )
        return self._convert_document_result or {
            "markdown_text": "# Fake Markdown\n\nConverted content.",
            "markdown_path": "/fake/workspace/_source_md/output.md",
            "source_type": source_type,
            "images_dir": None,
        }


class FakeRegistry:
    def __init__(
        self,
        entries: Optional[List[TemplateEntry]] = None,
        list_error: Optional[Exception] = None,
        refresh_error: Optional[Exception] = None,
        refresh_count: int = 0,
        resolve_error: Optional[Exception] = None,
        resolve_result: Optional[List[Path]] = None,
    ) -> None:
        self._entries = entries or []
        self._list_error = list_error
        self._refresh_error = refresh_error
        self._refresh_count = refresh_count
        self._resolve_error = resolve_error
        self._resolve_result = resolve_result or []
        self.ensure_fresh_calls = 0
        self.list_calls: List[Optional[str]] = []
        self.refresh_calls = 0
        self.resolve_calls: List[List[str]] = []

    def ensure_fresh(self) -> None:
        self.ensure_fresh_calls += 1

    def list_templates(self, kind=None) -> List[TemplateEntry]:
        self.list_calls.append(kind)
        if self._list_error is not None:
            raise self._list_error
        return [e for e in self._entries if kind is None or e.kind == kind]

    def refresh(self) -> int:
        self.refresh_calls += 1
        if self._refresh_error is not None:
            raise self._refresh_error
        return self._refresh_count

    def resolve_roots(self, template_ids):
        self.resolve_calls.append(list(template_ids))
        if self._resolve_error is not None:
            raise self._resolve_error
        return list(self._resolve_result)


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch):
    def _install(service: FakeService, registry: Optional[FakeRegistry] = None) -> TestClient:
        monkeypatch.setattr(routes, "_service", service)
        monkeypatch.setattr(routes, "_registry", registry or FakeRegistry())
        return TestClient(app)

    return _install


# --------------------------------------------------------------------------- #
# /environment
# --------------------------------------------------------------------------- #
def test_environment_ready(client):
    resp = client(FakeService()).get(f"{_PREFIX}/environment")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ready"] is True
    assert body["skill_root"] == "/fake/skill"


def test_environment_not_ready(client):
    resp = client(FakeService(env_error=PptMasterEnvError("no skill"))).get(
        f"{_PREFIX}/environment"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ready"] is False
    assert "no skill" in body["error"]


# --------------------------------------------------------------------------- #
# /render-svgs
# --------------------------------------------------------------------------- #
def test_render_svgs_success(client, tmp_path: Path):
    out = tmp_path / "deck.pptx"
    service = FakeService(
        result=RenderResult(
            success=True,
            output_path=out,
            quality_passed=True,
            summary={"total": 1},
            message="生成成功",
        )
    )
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg>1</svg>", "<svg>2</svg>"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["output_path"] == str(out)
    assert service.render_svgs_calls[0][0] == ["<svg>1</svg>", "<svg>2</svg>"]


def test_render_svgs_quality_failure_is_200(client, tmp_path: Path):
    service = FakeService(
        result=RenderResult(
            success=False,
            quality_passed=False,
            blocking_errors=[{"code": "E1"}],
            message="质量门禁未通过",
        )
    )
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg/>"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is False
    assert body["blocking_errors"] == [{"code": "E1"}]


def test_render_svgs_bad_workspace_is_400(client, tmp_path: Path):
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path / "missing"),
            "filename": "deck.pptx",
            "svg_slides": ["<svg/>"],
        },
    )
    assert resp.status_code == 400


def test_render_svgs_empty_slides_is_422(client, tmp_path: Path):
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": [],
        },
    )
    assert resp.status_code == 422


def test_render_svgs_input_error_is_400(client, tmp_path: Path):
    service = FakeService(render_error=PresentationInputError("bad svg"))
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg/>"],
        },
    )
    assert resp.status_code == 400
    assert "bad svg" in resp.json()["detail"]


# --------------------------------------------------------------------------- #
# /render-project
# --------------------------------------------------------------------------- #
def test_render_project_success(client, tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    service = FakeService(result=RenderResult(success=True, quality_passed=True))
    resp = client(service).post(
        f"{_PREFIX}/render-project",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "project_path": str(project),
        },
    )
    assert resp.status_code == 200
    assert service.render_project_calls[0][0] == project


def test_render_project_outside_workspace_is_400(client, tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-project",
        json={
            "workspace_path": str(workspace),
            "filename": "deck.pptx",
            "project_path": str(outside),
        },
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# 模板：选择 -> 解析根路径 -> 传给 service
# --------------------------------------------------------------------------- #
def test_render_svgs_passes_resolved_template_roots(client, tmp_path: Path):
    root = tmp_path / "brands" / "acme"
    root.mkdir(parents=True)
    registry = FakeRegistry(resolve_result=[root])
    service = FakeService(
        result=RenderResult(success=True, quality_passed=True, templates_applied=["acme"])
    )
    resp = client(service, registry).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg/>"],
            "template_ids": ["brand:acme"],
        },
    )
    assert resp.status_code == 200
    assert registry.resolve_calls == [["brand:acme"]]
    assert service.render_svgs_calls[0][2] == [root]
    assert resp.json()["templates_applied"] == ["acme"]


def test_render_svgs_unknown_template_is_400(client, tmp_path: Path):
    registry = FakeRegistry(resolve_error=PresentationInputError("未知模板：brand:nope"))
    resp = client(FakeService(), registry).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg/>"],
            "template_ids": ["brand:nope"],
        },
    )
    assert resp.status_code == 400
    assert "未知模板" in resp.json()["detail"]


def test_render_project_passes_resolved_template_roots(client, tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    root = tmp_path / "layouts" / "brief"
    root.mkdir(parents=True)
    registry = FakeRegistry(resolve_result=[root])
    service = FakeService()
    resp = client(service, registry).post(
        f"{_PREFIX}/render-project",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "project_path": str(project),
            "template_ids": ["layout:brief"],
        },
    )
    assert resp.status_code == 200
    assert service.render_project_calls[0][2] == [root]


# --------------------------------------------------------------------------- #
# 动效与备注（P3.1）
# --------------------------------------------------------------------------- #
def _motion_body(tmp_path: Path, **motion) -> dict:
    return {
        "workspace_path": str(tmp_path),
        "filename": "deck.pptx",
        "svg_slides": ["<svg>1</svg>", "<svg>2</svg>"],
        "motion": motion,
    }


def test_render_svgs_without_motion_passes_none(client, tmp_path: Path):
    service = FakeService()
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg/>"],
        },
    )
    assert resp.status_code == 200
    assert service.render_svgs_calls[0][3] is None
    assert resp.json()["motion_applied"] == {}


def test_render_svgs_passes_motion_options(client, tmp_path: Path):
    service = FakeService()
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json=_motion_body(
            tmp_path,
            transition="fade",
            transition_duration=0.5,
            auto_advance=3.0,
            notes=["第 1 页", "第 2 页"],
        ),
    )
    assert resp.status_code == 200
    motion = service.render_svgs_calls[0][3]
    assert isinstance(motion, MotionOptions)
    assert motion.transition == "fade"
    assert motion.transition_duration == 0.5
    assert motion.auto_advance == 3.0
    assert motion.notes == ("第 1 页", "第 2 页")


def test_render_svgs_unknown_transition_is_400(client, tmp_path: Path):
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json=_motion_body(tmp_path, transition="bogus"),
    )
    assert resp.status_code == 400
    assert "转场" in resp.json()["detail"]


def test_render_svgs_duration_out_of_range_is_400(client, tmp_path: Path):
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json=_motion_body(tmp_path, transition_duration=9.0),
    )
    assert resp.status_code == 400
    assert "转场时长" in resp.json()["detail"]


def test_render_svgs_notes_length_mismatch_is_400(client, tmp_path: Path):
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json=_motion_body(tmp_path, notes=["只有一条"]),
    )
    assert resp.status_code == 400
    assert "备注" in resp.json()["detail"]


def test_render_svgs_response_includes_motion_applied(client, tmp_path: Path):
    service = FakeService(
        result=RenderResult(
            success=True,
            quality_passed=True,
            motion_applied={"transition": "fade", "notes_count": 2},
        )
    )
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json=_motion_body(tmp_path, transition="fade", notes=["a", "b"]),
    )
    assert resp.status_code == 200
    assert resp.json()["motion_applied"] == {"transition": "fade", "notes_count": 2}


# --------------------------------------------------------------------------- #
# 旁白（P3.2）
# --------------------------------------------------------------------------- #
def test_environment_returns_narration_ready(client):
    resp = client(FakeService()).get(f"{_PREFIX}/environment")
    assert resp.status_code == 200
    assert resp.json()["narration_ready"] is True


def test_environment_returns_tts_providers(client):
    resp = client(FakeService()).get(f"{_PREFIX}/environment")
    assert resp.status_code == 200
    assert resp.json()["tts_providers"] == {"edge": True, "openai": False}


def test_render_svgs_passes_narration(client, tmp_path: Path):
    service = FakeService(
        result=RenderResult(
            success=True,
            quality_passed=True,
            narration_applied={"voice": "zh-CN-XiaoxiaoNeural", "slide_count": 2},
        )
    )
    body = {
        "workspace_path": str(tmp_path),
        "filename": "deck.pptx",
        "svg_slides": ["<svg>1</svg>", "<svg>2</svg>"],
        "motion": {"notes": ["a", "b"]},
        "narration": {"provider": "edge", "voice": "zh-CN-XiaoxiaoNeural", "rate": "+0%"},
    }
    resp = client(service).post(f"{_PREFIX}/render-svgs", json=body)
    assert resp.status_code == 200
    # render_svgs_calls[0][4] 是 narration
    narration = service.render_svgs_calls[0][4]
    assert narration is not None
    assert narration.voice == "zh-CN-XiaoxiaoNeural"
    assert resp.json()["narration_applied"]["voice"] == "zh-CN-XiaoxiaoNeural"


def test_render_svgs_narration_without_notes_is_400(client, tmp_path: Path):
    """路由层不做备注校验（交给 service 层），但空 motion + narration 时 service 会 400。
    此处用 FakeService 模拟 service 层抛 PresentationInputError。"""
    service = FakeService(render_error=PresentationInputError("启用旁白时必须为每页填写备注"))
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg>1</svg>"],
            "narration": {"provider": "edge"},
        },
    )
    assert resp.status_code == 400
    assert "备注" in resp.json()["detail"]


def test_render_svgs_narration_unknown_provider_is_400(client, tmp_path: Path):
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg>1</svg>"],
            "motion": {"notes": ["a"]},
            "narration": {"provider": "not-a-provider"},
        },
    )
    assert resp.status_code == 400
    assert "provider" in resp.json()["detail"]


def test_render_svgs_narration_missing_api_key_is_400(client, tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    resp = client(FakeService()).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg>1</svg>"],
            "motion": {"notes": ["a"]},
            "narration": {"provider": "openai", "voice_id": "alloy"},
        },
    )
    assert resp.status_code == 400
    assert "OPENAI_API_KEY" in resp.json()["detail"]


def test_render_svgs_narration_with_api_key_is_accepted(
    client, tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    service = FakeService()
    resp = client(service).post(
        f"{_PREFIX}/render-svgs",
        json={
            "workspace_path": str(tmp_path),
            "filename": "deck.pptx",
            "svg_slides": ["<svg>1</svg>"],
            "motion": {"notes": ["a"]},
            "narration": {"provider": "openai", "voice_id": "alloy"},
        },
    )
    assert resp.status_code == 200
    narration = service.render_svgs_calls[0][4]
    assert narration is not None
    assert narration.provider == "openai"
    assert narration.voice_id == "alloy"


# --------------------------------------------------------------------------- #
# /templates 与 /templates/refresh
# --------------------------------------------------------------------------- #
def test_list_templates_available(client):
    registry = FakeRegistry(entries=[_template("brand", "acme"), _template("style", "clean")])
    resp = client(FakeService(), registry).get(f"{_PREFIX}/templates")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert [t["template_id"] for t in body["templates"]] == ["acme", "clean"]
    assert body["templates"][0]["page_types"] == ["cover"]
    assert registry.ensure_fresh_calls == 1
    assert registry.list_calls == [None]


def test_list_templates_filters_by_kind(client):
    registry = FakeRegistry(entries=[_template("brand", "acme"), _template("style", "clean")])
    resp = client(FakeService(), registry).get(f"{_PREFIX}/templates?kind=style")
    assert resp.status_code == 200
    assert [t["template_id"] for t in resp.json()["templates"]] == ["clean"]
    assert registry.list_calls == ["style"]


def test_list_templates_env_missing_is_200_unavailable(client):
    registry = FakeRegistry(list_error=PptMasterEnvError("no skill"))
    resp = client(FakeService(), registry).get(f"{_PREFIX}/templates")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is False
    assert "no skill" in body["error"]


def test_list_templates_bad_kind_is_400(client):
    registry = FakeRegistry(list_error=PresentationInputError("未知模板种类：foo"))
    resp = client(FakeService(), registry).get(f"{_PREFIX}/templates?kind=foo")
    assert resp.status_code == 400
    assert "未知模板种类" in resp.json()["detail"]


def test_refresh_templates_returns_count(client):
    registry = FakeRegistry(refresh_count=7)
    resp = client(FakeService(), registry).post(f"{_PREFIX}/templates/refresh")
    assert resp.status_code == 200
    assert resp.json() == {"available": True, "count": 7, "error": None}
    assert registry.refresh_calls == 1


def test_refresh_templates_env_missing_is_200_unavailable(client):
    registry = FakeRegistry(refresh_error=PptMasterEnvError("no skill"))
    resp = client(FakeService(), registry).post(f"{_PREFIX}/templates/refresh")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is False
    assert body["count"] == 0


# --------------------------------------------------------------------------- #
# /convert-document (Layer B)
# --------------------------------------------------------------------------- #


def test_convert_document_success(client, tmp_path: Path):
    """成功上传 → 200 + markdown_text。"""
    import base64

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_service = FakeService()
    fake_service._convert_document_result = {
        "markdown_text": "# Test Document\n\nConverted content here.",
        "markdown_path": str(workspace / "_source_md" / "output.md"),
        "source_type": "pdf",
        "images_dir": None,
    }
    file_content = b"%PDF-1.4 fake pdf content"
    file_b64 = base64.b64encode(file_content).decode("ascii")

    resp = client(fake_service).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "filename": "test.pdf",
            "file_base64": file_b64,
            "source_type": "pdf",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["markdown_text"] == "# Test Document\n\nConverted content here."
    assert body["source_type"] == "pdf"
    assert "markdown_path" in body
    assert len(fake_service.convert_document_calls) == 1


def test_convert_document_unsupported_source_type_is_400(client, tmp_path: Path):
    """不支持的 source_type → 400。"""
    import base64

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    file_b64 = base64.b64encode(b"fake content").decode("ascii")

    resp = client(FakeService()).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "filename": "test.xyz",
            "file_base64": file_b64,
            "source_type": "unsupported_type",
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "不支持的源类型" in detail
    assert "unsupported_type" in detail


def test_convert_document_invalid_base64_is_400(client, tmp_path: Path):
    """非法 base64 → 400。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    resp = client(FakeService()).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "filename": "test.pdf",
            "file_base64": "not-valid-base64!!!",
            "source_type": "auto",
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "base64 解码失败" in detail


def test_convert_document_missing_workspace_is_400(client, tmp_path: Path):
    """workspace 不存在 → 400。"""
    import base64

    workspace = tmp_path / "nonexistent"
    file_b64 = base64.b64encode(b"fake content").decode("ascii")

    resp = client(FakeService()).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "filename": "test.pdf",
            "file_base64": file_b64,
            "source_type": "auto",
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "does not exist" in detail or "not exist" in detail


def test_convert_document_auto_type_success(client, tmp_path: Path):
    """source_type=auto 时后端自动推断。"""
    import base64

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_service = FakeService()
    fake_service._convert_document_result = {
        "markdown_text": "# Auto-detected\n\nContent.",
        "markdown_path": str(workspace / "_source_md" / "output.md"),
        "source_type": "auto",
        "images_dir": None,
    }
    file_b64 = base64.b64encode(b"fake docx content").decode("ascii")

    resp = client(fake_service).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "filename": "test.docx",
            "file_base64": file_b64,
            "source_type": "auto",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["source_type"] == "auto"
    assert body["markdown_text"] == "# Auto-detected\n\nContent."


def test_convert_document_source_path_success(client, tmp_path: Path):
    """source_path（工作区内已有文件）→ 200 + markdown_text。"""
    workspace = tmp_path / "workspace"
    (workspace / "docs").mkdir(parents=True)
    (workspace / "docs" / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
    fake_service = FakeService()
    fake_service._convert_document_result = {
        "markdown_text": "# Paper\n\nContent.",
        "markdown_path": str(workspace / "_source_md" / "paper.md"),
        "source_type": "pdf",
        "images_dir": None,
    }

    resp = client(fake_service).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "source_path": "docs/paper.pdf",
            "source_type": "pdf",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["markdown_text"] == "# Paper\n\nContent."
    assert len(fake_service.convert_document_calls) == 1
    _, resolved, source_type = fake_service.convert_document_calls[0]
    assert resolved == (workspace / "docs" / "paper.pdf").resolve()
    assert source_type == "pdf"


def test_convert_document_source_path_escaping_workspace_is_400(client, tmp_path: Path):
    """source_path 越出 workspace → 400。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (tmp_path / "outside.pdf").write_bytes(b"%PDF-1.4 fake")

    resp = client(FakeService()).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "source_path": "../outside.pdf",
            "source_type": "pdf",
        },
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]


def test_convert_document_source_path_missing_file_is_400(client, tmp_path: Path):
    """source_path 指向不存在的文件 → 400。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    resp = client(FakeService()).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "source_path": "docs/missing.pdf",
            "source_type": "pdf",
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "源文件不存在" in detail


def test_convert_document_without_source_is_400(client, tmp_path: Path):
    """既无 file_base64 也无 source_path → 400。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    resp = client(FakeService()).post(
        f"{_PREFIX}/convert-document",
        json={
            "workspace_path": str(workspace),
            "source_type": "auto",
        },
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "需要提供" in detail
