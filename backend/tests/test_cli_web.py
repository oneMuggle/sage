"""Tests for backend.cli.web — the web-fallback launcher logic.

These cover the pure/seam-injected pieces so the packaged SageWeb.cmd and the
dev sage-web.bat share one tested implementation.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.cli import web

# ── build_web_url ────────────────────────────────────────────────────────────


def test_build_web_url_includes_token() -> None:
    assert web.build_web_url(8765, "abc123") == "http://127.0.0.1:8765/?token=abc123"


def test_build_web_url_quotes_unsafe_token_chars() -> None:
    url = web.build_web_url(9000, "a b/c+d&e")
    assert url.startswith("http://127.0.0.1:9000/?token=")
    assert " " not in url
    assert "%26" in url  # '&' encoded so it can't split query params


def test_build_web_url_uses_configured_host() -> None:
    assert web.build_web_url(8765, "t", "192.168.1.10") == "http://192.168.1.10:8765/?token=t"


def test_build_web_url_maps_wildcard_host_to_loopback() -> None:
    assert web.build_web_url(8765, "t", "0.0.0.0") == "http://127.0.0.1:8765/?token=t"


def test_build_web_url_brackets_ipv6_host() -> None:
    assert web.build_web_url(8765, "t", "::1") == "http://[::1]:8765/?token=t"


# ── pick_port ────────────────────────────────────────────────────────────────


def test_pick_port_returns_preferred_when_free() -> None:
    assert web.pick_port(8765, is_free=lambda _p: True) == 8765


def test_pick_port_skips_occupied_ports() -> None:
    free_at = 8767
    is_free = lambda p: p >= free_at  # noqa: E731
    assert web.pick_port(8765, is_free=is_free) == free_at


def test_pick_port_raises_when_all_busy() -> None:
    with pytest.raises(web.WebFallbackError):
        web.pick_port(8765, is_free=lambda _p: False, attempts=3)


# ── find_modern_browser ──────────────────────────────────────────────────────


def _modern_version_reader(_exe: Path, **_kwargs) -> tuple[int, ...]:
    """Version reader stub — every candidate reports a compatible version."""
    return (120, 0, 6099, 109)


def test_find_modern_browser_returns_first_existing_candidate() -> None:
    env = {"ProgramFiles": r"C:\Program Files"}
    target = Path(r"C:\Program Files") / r"Google\Chrome\Application\chrome.exe"
    found = web.find_modern_browser(
        env,
        exists=lambda p: p == target,
        os_name="nt",
        version_reader=_modern_version_reader,
    )
    assert found == ("Google Chrome", target)


def test_find_modern_browser_prefers_chrome_over_firefox() -> None:
    env = {
        "ProgramFiles": r"C:\Program Files",
        "LOCALAPPDATA": r"C:\Users\user\AppData\Local",
    }
    chrome = Path(r"C:\Users\user\AppData\Local") / r"Google\Chrome\Application\chrome.exe"
    firefox = Path(r"C:\Program Files") / r"Mozilla Firefox\firefox.exe"
    found = web.find_modern_browser(
        env,
        exists=lambda p: p in (chrome, firefox),
        os_name="nt",
        version_reader=_modern_version_reader,
    )
    assert found is not None
    assert found[0] == "Google Chrome"


def test_find_modern_browser_none_off_windows() -> None:
    """With no browser present on a POSIX box, nothing qualifies."""
    assert (
        web.find_modern_browser(
            {},
            exists=lambda _p: False,
            os_name="posix",
            version_reader=_modern_version_reader,
            which=lambda _name: None,
        )
        is None
    )


def test_find_modern_browser_detects_macos_chrome() -> None:
    """macOS candidates are probed by absolute path."""
    target = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    found = web.find_modern_browser(
        {},
        exists=lambda p: p == target,
        os_name="posix",
        version_reader=_modern_version_reader,
        which=lambda _name: None,
    )
    assert found == ("Google Chrome", target)


def test_find_modern_browser_none_when_absent() -> None:
    assert (
        web.find_modern_browser(
            {"ProgramFiles": r"C:\Program Files"},
            exists=lambda _p: False,
            os_name="nt",
            version_reader=_modern_version_reader,
        )
        is None
    )


def test_find_modern_browser_none_when_version_too_low() -> None:
    """An existing browser below the minimum version does not qualify."""
    env = {"ProgramFiles": r"C:\Program Files"}
    target = Path(r"C:\Program Files") / r"Google\Chrome\Application\chrome.exe"
    found = web.find_modern_browser(
        env,
        exists=lambda p: p == target,
        os_name="nt",
        version_reader=lambda _exe, **_kw: (90,),
    )
    assert found is None


# ── prepare_runtime_env ──────────────────────────────────────────────────────


def test_prepare_runtime_env_sets_web_mode_and_token() -> None:
    env: dict[str, str] = {}
    port, token = web.prepare_runtime_env(env, is_free=lambda _p: True)

    assert env["SAGE_WEB_MODE"] == "1"
    assert token
    assert len(token) >= 20
    assert env["SAGE_LOCAL_AUTH_TOKEN"] == token
    assert env["PYTHON_BACKEND_PORT"] == str(port)
    assert port == web.DEFAULT_PORT
    assert env["BACKEND_URL"] == f"http://127.0.0.1:{port}"


def test_prepare_runtime_env_preserves_provided_token() -> None:
    env = {"SAGE_LOCAL_AUTH_TOKEN": "fixed-token"}
    _, token = web.prepare_runtime_env(env, is_free=lambda _p: True)
    assert token == "fixed-token"


def test_prepare_runtime_env_uses_requested_port() -> None:
    env = {"PYTHON_BACKEND_PORT": "9100"}
    port, _ = web.prepare_runtime_env(env, is_free=lambda _p: True)
    assert port == 9100
    assert env["BACKEND_URL"] == "http://127.0.0.1:9100"


def test_prepare_runtime_env_probes_configured_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def _probe(port: int, host: str = "127.0.0.1") -> bool:
        seen.append(host)
        return True

    monkeypatch.setattr(web, "_port_is_free", _probe)
    env = {"PYTHON_BACKEND_PORT": "8765", "SAGE_BACKEND_HOST": "192.168.1.10"}
    web.prepare_runtime_env(env)
    assert seen == ["192.168.1.10"]


def test_prepare_runtime_env_backend_url_follows_configured_host() -> None:
    env = {"PYTHON_BACKEND_PORT": "9100", "SAGE_BACKEND_HOST": "192.168.1.10"}
    web.prepare_runtime_env(env, is_free=lambda _p: True)
    assert env["BACKEND_URL"] == "http://192.168.1.10:9100"


def test_prepare_runtime_env_backend_url_maps_wildcard_host() -> None:
    env = {"PYTHON_BACKEND_PORT": "9100", "SAGE_BACKEND_HOST": "0.0.0.0"}
    web.prepare_runtime_env(env, is_free=lambda _p: True)
    assert env["BACKEND_URL"] == "http://127.0.0.1:9100"


# ── resolve_dist_path / ensure_dist ─────────────────────────────────────────


def test_resolve_dist_path_honours_env_override(tmp_path: Path) -> None:
    assert web.resolve_dist_path({"SAGE_WEB_DIST_PATH": str(tmp_path)}) == tmp_path


def test_resolve_dist_path_default_points_at_repo_dist_web() -> None:
    resolved = web.resolve_dist_path({})
    assert resolved.name == "dist-web"
    # parents[2] of backend/cli/web.py is the repo root, which contains backend/
    assert (resolved.parent / "backend").is_dir()


def test_ensure_dist_raises_when_index_missing(tmp_path: Path) -> None:
    with pytest.raises(web.WebFallbackError):
        web.ensure_dist(tmp_path)


def test_ensure_dist_passes_when_index_present(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    web.ensure_dist(tmp_path)  # no raise


# ── wait_for_health ─────────────────────────────────────────────────────────


class _Resp:
    status = 200

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


def test_wait_for_health_true_on_200() -> None:
    assert web.wait_for_health(8765, timeout=1.0, opener=lambda *a, **k: _Resp()) is True


def test_wait_for_health_false_on_timeout() -> None:
    def _boom(*_a: object, **_k: object) -> object:
        raise OSError("refused")

    assert web.wait_for_health(8765, timeout=0.05, interval=0.01, opener=_boom) is False


def test_wait_for_health_uses_configured_host() -> None:
    seen: list[str] = []

    def _opener(url: str, **_kwargs: object) -> _Resp:
        seen.append(url)
        return _Resp()

    assert web.wait_for_health(8765, host="10.0.0.5", timeout=1.0, opener=_opener) is True
    assert seen == ["http://10.0.0.5:8765/health"]


# ── main ─────────────────────────────────────────────────────────────────────


def test_main_exits_2_when_dist_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web, "prepare_runtime_env", lambda environ, **_: (8765, "t"))
    monkeypatch.setenv("SAGE_WEB_DIST_PATH", str(tmp_path))

    assert web.main(["--no-browser"]) == 2


# ── _parse_version ───────────────────────────────────────────────────────────


def test_parse_version_extracts_first_version() -> None:
    assert web._parse_version("Google Chrome 120.0.6099.109") == (120, 0, 6099, 109)
    assert web._parse_version("Mozilla Firefox 115.0") == (115, 0)
    assert web._parse_version("109") == (109,)


def test_parse_version_returns_none_when_no_version() -> None:
    assert web._parse_version("No version here") is None
    assert web._parse_version("") is None


# ── _read_browser_version ────────────────────────────────────────────────────


def test_read_browser_version_parses_stdout() -> None:
    class _Result:
        stdout = "Google Chrome 120.0.6099.109\n"
        stderr = ""

    def _fake_run(*_a, **_k):
        return _Result()

    version = web._read_browser_version(Path("/fake/chrome"), runner=_fake_run)
    assert version == (120, 0, 6099, 109)


def test_read_browser_version_falls_back_to_stderr() -> None:
    class _Result:
        stdout = ""
        stderr = "Mozilla Firefox 115.0\n"

    def _fake_run(*_a, **_k):
        return _Result()

    version = web._read_browser_version(Path("/fake/firefox"), runner=_fake_run)
    assert version == (115, 0)


def test_read_browser_version_returns_none_on_timeout() -> None:
    import subprocess

    def _fake_run(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="fake", timeout=3)

    version = web._read_browser_version(Path("/fake/chrome"), runner=_fake_run)
    assert version is None


# ── detect_installed_browsers ────────────────────────────────────────────────


def _fake_version_reader(_exe: Path, **_kwargs) -> tuple[int, ...]:
    """Mock version reader that returns a compatible version."""
    return (120, 0, 6099, 109)


def test_detect_installed_browsers_windows_finds_chrome() -> None:
    env = {"ProgramFiles": r"C:\Program Files"}
    target = Path(r"C:\Program Files") / r"Google\Chrome\Application\chrome.exe"
    browsers = web.detect_installed_browsers(
        env,
        os_name="nt",
        exists=lambda p: p == target,
        version_reader=_fake_version_reader,
    )
    assert len(browsers) == 1
    assert browsers[0].id == "chrome"
    assert browsers[0].compatible is True
    assert browsers[0].version == (120, 0, 6099, 109)


def test_detect_installed_borders_linux_deduplicates_by_id() -> None:
    # google-chrome and google-chrome-stable both map to id "chrome"
    def _fake_which(name):
        if name == "google-chrome":
            return "/usr/bin/google-chrome"
        if name == "google-chrome-stable":
            return "/usr/bin/google-chrome-stable"
        return None

    browsers = web.detect_installed_browsers(
        {},
        os_name="posix",
        which=_fake_which,
        version_reader=_fake_version_reader,
    )
    # Should only have one chrome entry (first match wins)
    chrome_browsers = [b for b in browsers if b.id == "chrome"]
    assert len(chrome_browsers) == 1
    assert chrome_browsers[0].executable == Path("/usr/bin/google-chrome")


def test_detect_installed_browsers_marks_incompatible_when_version_low() -> None:
    env = {"ProgramFiles": r"C:\Program Files"}
    target = Path(r"C:\Program Files") / r"Google\Chrome\Application\chrome.exe"

    def _low_version(_exe, **_kwargs):
        return (90,)  # Below minimum 109

    browsers = web.detect_installed_browsers(
        env,
        os_name="nt",
        exists=lambda p: p == target,
        version_reader=_low_version,
    )
    assert len(browsers) == 1
    assert browsers[0].compatible is False


def test_detect_installed_browsers_marks_incompatible_when_version_unparseable() -> None:
    env = {"ProgramFiles": r"C:\Program Files"}
    target = Path(r"C:\Program Files") / r"Google\Chrome\Application\chrome.exe"

    def _bad_version(_exe, **_kwargs):
        return None

    browsers = web.detect_installed_browsers(
        env,
        os_name="nt",
        exists=lambda p: p == target,
        version_reader=_bad_version,
    )
    assert len(browsers) == 1
    assert browsers[0].version is None
    assert browsers[0].compatible is False


# ── Browser preference persistence ───────────────────────────────────────────


def test_load_browser_preference_returns_none_when_no_env_var() -> None:
    assert web._load_browser_preference({}) is None


def test_load_browser_preference_returns_none_when_file_missing(tmp_path: Path) -> None:
    env = {"SAGE_USER_DATA_DIR": str(tmp_path / "nonexistent")}
    assert web._load_browser_preference(env) is None


def test_save_and_load_browser_preference_roundtrip(tmp_path: Path) -> None:
    env = {"SAGE_USER_DATA_DIR": str(tmp_path)}
    assert web._save_browser_preference(env, "chrome") is True
    loaded = web._load_browser_preference(env)
    assert loaded == "chrome"
    # Check file exists
    pref_file = tmp_path / "web-browser.json"
    assert pref_file.is_file()


def test_load_browser_preference_handles_invalid_json(tmp_path: Path) -> None:
    env = {"SAGE_USER_DATA_DIR": str(tmp_path)}
    pref_file = tmp_path / "web-browser.json"
    pref_file.write_text("not json", encoding="utf-8")
    assert web._load_browser_preference(env) is None


def test_resolve_browser_preference_cli_overrides_all(tmp_path: Path) -> None:
    env = {"SAGE_USER_DATA_DIR": str(tmp_path), "SAGE_WEB_BROWSER": "firefox"}
    web._save_browser_preference(env, "edge")
    assert web.resolve_browser_preference(env, cli_browser="chrome") == "chrome"


def test_resolve_browser_preference_env_overrides_file(tmp_path: Path) -> None:
    env = {"SAGE_USER_DATA_DIR": str(tmp_path), "SAGE_WEB_BROWSER": "firefox"}
    web._save_browser_preference(env, "edge")
    assert web.resolve_browser_preference(env) == "firefox"


def test_resolve_browser_preference_file_used_when_no_cli_or_env(tmp_path: Path) -> None:
    env = {"SAGE_USER_DATA_DIR": str(tmp_path)}
    web._save_browser_preference(env, "chrome")
    assert web.resolve_browser_preference(env) == "chrome"


def test_resolve_browser_preference_returns_none_when_nothing_set() -> None:
    assert web.resolve_browser_preference({}) is None


# ── _match_preference ────────────────────────────────────────────────────────


def _candidate(browser_id: str = "chrome", executable: str = "/usr/bin/google-chrome"):
    """Build a compatible BrowserCandidate for preference-matching tests."""
    return web.BrowserCandidate(
        id=browser_id,
        display_name=browser_id.title(),
        executable=Path(executable),
        version=(120, 0, 6099, 109),
        min_version=(109,),
        compatible=True,
    )


def test_match_preference_matches_by_id() -> None:
    chrome = _candidate("chrome")
    assert web._match_preference([chrome], "chrome") is chrome


def test_match_preference_matches_by_absolute_path(tmp_path: Path) -> None:
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    candidate = _candidate("chrome", str(exe))
    assert web._match_preference([candidate], str(exe)) is candidate


def test_match_preference_returns_none_when_unknown_id() -> None:
    assert web._match_preference([_candidate("chrome")], "firefox") is None


def test_match_preference_returns_none_when_preference_is_empty() -> None:
    assert web._match_preference([_candidate("chrome")], None) is None


# ── _launch_and_save ─────────────────────────────────────────────────────────


def test_launch_and_save_persists_preference_when_not_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web, "_launch_browser_app_mode", lambda _c, _u: object())

    assert web._launch_and_save(_candidate("chrome"), "http://x", explicit=False) is True
    assert web._load_browser_preference({"SAGE_USER_DATA_DIR": str(tmp_path)}) == "chrome"


def test_launch_and_save_skips_preference_when_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web, "_launch_browser_app_mode", lambda _c, _u: object())

    assert web._launch_and_save(_candidate("chrome"), "http://x", explicit=True) is True
    assert web._load_browser_preference({"SAGE_USER_DATA_DIR": str(tmp_path)}) is None


def test_launch_and_save_returns_false_when_launch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(_candidate, _url):
        raise OSError("no such binary")

    monkeypatch.setattr(web, "_launch_browser_app_mode", _boom)
    assert web._launch_and_save(_candidate("chrome"), "http://x", explicit=False) is False


# ── _open_browser_when_ready ────────────────────────────────────────────────


def _prepare_launch_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neutralize ambient browser preferences for launcher tests."""
    monkeypatch.delenv("SAGE_WEB_BROWSER", raising=False)
    monkeypatch.delenv("SAGE_USER_DATA_DIR", raising=False)


def test_open_browser_when_ready_uses_saved_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved preference wins over the detection order."""
    _prepare_launch_env(monkeypatch)
    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
    web._save_browser_preference({"SAGE_USER_DATA_DIR": str(tmp_path)}, "firefox")

    launched = []
    monkeypatch.setattr(web, "wait_for_health", lambda *_a, **_k: True)
    monkeypatch.setattr(
        web,
        "detect_installed_browsers",
        lambda _env: [_candidate("chrome"), _candidate("firefox", "/usr/bin/firefox")],
    )
    monkeypatch.setattr(
        web, "_launch_browser_app_mode", lambda c, _u: launched.append(c.id)
    )

    web._open_browser_when_ready(8765, "http://127.0.0.1:8765/")
    assert launched == ["firefox"]


def test_open_browser_when_ready_falls_through_when_launch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing launch must fall through to the next compatible candidate."""
    _prepare_launch_env(monkeypatch)

    launched = []

    def _fake_launch(candidate, _url):
        if candidate.id == "chrome":
            raise OSError("boom")
        launched.append(candidate.id)

    monkeypatch.setattr(web, "wait_for_health", lambda *_a, **_k: True)
    monkeypatch.setattr(
        web,
        "detect_installed_browsers",
        lambda _env: [_candidate("chrome"), _candidate("firefox", "/usr/bin/firefox")],
    )
    monkeypatch.setattr(web, "_launch_browser_app_mode", _fake_launch)

    web._open_browser_when_ready(8765, "http://127.0.0.1:8765/")
    assert launched == ["firefox"]


# ── _browser_family_for_path / _candidate_from_path ───────────────────────


def test_browser_family_for_path_recognises_chrome() -> None:
    assert web._browser_family_for_path(Path("/opt/portable/chrome")) == (
        "chrome",
        "Google Chrome",
    )
    assert web._browser_family_for_path(Path("C:\\tools\\chrome.exe")) == (
        "chrome",
        "Google Chrome",
    )
    assert web._browser_family_for_path(Path("/usr/bin/chromium")) == (
        "chrome",
        "Google Chrome",
    )


def test_browser_family_for_path_recognises_edge() -> None:
    assert web._browser_family_for_path(Path("C:\\msedge.exe")) == (
        "edge",
        "Microsoft Edge",
    )
    assert web._browser_family_for_path(Path("/usr/bin/microsoft-edge")) == (
        "edge",
        "Microsoft Edge",
    )


def test_browser_family_for_path_recognises_firefox() -> None:
    assert web._browser_family_for_path(Path("/opt/firefox")) == (
        "firefox",
        "Mozilla Firefox",
    )


def test_browser_family_for_path_rejects_unknown_executable() -> None:
    """An unknown binary is never launched blindly."""
    assert web._browser_family_for_path(Path("/usr/bin/notepad")) is None
    assert web._browser_family_for_path(Path("/opt/evil.exe")) is None


def test_candidate_from_path_returns_none_for_relative_path(tmp_path: Path) -> None:
    """A bare id like 'chrome' is not interpreted as a path."""
    assert web._candidate_from_path(Path("chrome")) is None


def test_candidate_from_path_returns_none_for_missing_file() -> None:
    """A non-existent path must not be used."""
    assert web._candidate_from_path(Path("/opt/portable/does-not-exist")) is None


def test_candidate_from_path_returns_none_for_unknown_family(tmp_path: Path) -> None:
    """An existing but unrecognised executable must be rejected."""
    unknown = tmp_path / "notepad"
    unknown.write_text("#!/bin/sh\n", encoding="utf-8")
    assert web._candidate_from_path(unknown) is None


def test_candidate_from_path_builds_compatible_candidate(
    tmp_path: Path,
) -> None:
    """A portable chrome with a known version yields a compatible candidate."""
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")

    candidate = web._candidate_from_path(
        exe, version_reader=lambda _e, **_kw: (120, 0, 6099, 109)
    )
    assert candidate is not None
    assert candidate.id == "chrome"
    assert candidate.display_name == "Google Chrome"
    assert candidate.executable == exe
    assert candidate.version == (120, 0, 6099, 109)
    assert candidate.min_version == (109,)
    assert candidate.compatible is True


def test_candidate_from_path_marks_incompatible_when_version_too_low(
    tmp_path: Path,
) -> None:
    """The same version gate detection applies also holds for explicit paths."""
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")

    candidate = web._candidate_from_path(exe, version_reader=lambda _e, **_kw: (90,))
    assert candidate is not None
    assert candidate.compatible is False
    assert candidate.version == (90,)


def test_candidate_from_path_marks_incompatible_when_version_unreadable(
    tmp_path: Path,
) -> None:
    """Unreadable version on an explicit path → incompatible (never launched)."""
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")

    candidate = web._candidate_from_path(exe, version_reader=lambda _e, **_kw: None)
    assert candidate is not None
    assert candidate.version is None
    assert candidate.compatible is False


# ── _open_browser_when_ready with explicit path ───────────────────────────


def test_open_browser_when_ready_uses_explicit_portable_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--browser /path/to/portable/chrome launches it directly."""
    _prepare_launch_env(monkeypatch)
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")

    launched = []
    monkeypatch.setattr(web, "wait_for_health", lambda *_a, **_k: True)
    monkeypatch.setattr(web, "detect_installed_browsers", lambda _env: [])
    monkeypatch.setattr(web, "_launch_browser_app_mode", lambda c, _u: launched.append(c.id))
    monkeypatch.setattr(
        web, "_candidate_from_path", lambda path, **_kw: _candidate("chrome", str(exe))
    )

    web._open_browser_when_ready(8765, "http://127.0.0.1:8765/", cli_browser=str(exe))
    assert launched == ["chrome"]


def test_open_browser_when_ready_rejects_incompatible_explicit_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """An explicit path below the version gate is refused; the launcher falls
    through to auto-detected candidates instead."""
    _prepare_launch_env(monkeypatch)
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")

    launched = []
    incompatible = _candidate("chrome", str(exe))
    incompatible = web.BrowserCandidate(
        id=incompatible.id,
        display_name=incompatible.display_name,
        executable=incompatible.executable,
        version=(90,),
        min_version=incompatible.min_version,
        compatible=False,
    )
    monkeypatch.setattr(web, "wait_for_health", lambda *_a, **_k: True)
    monkeypatch.setattr(
        web,
        "detect_installed_browsers",
        lambda _env: [_candidate("edge", "/usr/bin/msedge")],
    )
    monkeypatch.setattr(web, "_launch_browser_app_mode", lambda c, _u: launched.append(c.id))
    monkeypatch.setattr(
        web, "_candidate_from_path", lambda path, **_kw: incompatible
    )

    web._open_browser_when_ready(8765, "http://127.0.0.1:8765/", cli_browser=str(exe))
    # Falls through to the auto-detected Edge
    assert launched == ["edge"]
    captured = capsys.readouterr().out
    assert "版本过低" in captured


# ── Windows version detection (HIGH-1 fix) ──────────────────────────────────


def test_chromium_major_from_version_dirs_reads_major() -> None:
    """Version-directory scan returns the highest major from X.Y.Z.W dirs."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "chrome.exe"
        exe.touch()
        # Create version directories
        (Path(tmp) / "120.0.6099.109").mkdir()
        (Path(tmp) / "119.0.6045.105").mkdir()
        (Path(tmp) / "not_a_version").mkdir()  # noise
        assert web._chromium_major_from_version_dirs(exe) == 120


def test_chromium_major_from_version_dirs_returns_none_when_empty() -> None:
    """No version dirs → None (caller falls through to --version)."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "chrome.exe"
        exe.touch()
        assert web._chromium_major_from_version_dirs(exe) is None


def test_linux_dedup_shows_chromium_and_chrome_separately() -> None:
    """chrome + chromium are different (id, display_name) → both shown."""

    def _fake_which(name):
        mapping = {
            "google-chrome": "/usr/bin/google-chrome",
            "chromium": "/usr/bin/chromium",
        }
        return mapping.get(name)

    browsers = web.detect_installed_browsers(
        {},
        os_name="posix",
        which=_fake_which,
        version_reader=_fake_version_reader,
    )
    chrome_browsers = [b for b in browsers if b.id == "chrome"]
    # google-chrome (display "Google Chrome") and chromium (display "Chromium")
    # are different (id, display_name) tuples → both present
    assert len(chrome_browsers) == 2
    names = {b.display_name for b in chrome_browsers}
    assert names == {"Google Chrome", "Chromium"}


def test_windows_dedup_same_browser_two_roots() -> None:
    """Chrome in both LOCALAPPDATA and ProgramFiles → one entry."""
    target_a = Path(r"C:\Users\Tester\AppData\Local") / r"Google\Chrome\Application\chrome.exe"
    target_b = Path(r"C:\Program Files") / r"Google\Chrome\Application\chrome.exe"

    def _exists(path):
        return path in {target_a, target_b}

    env = {
        "LOCALAPPDATA": r"C:\Users\Tester\AppData\Local",
        "ProgramFiles": r"C:\Program Files",
    }
    candidates = web._get_windows_candidates(env, exists=_exists)
    chrome_entries = [c for c in candidates if c[0] == "chrome"]
    # Same (id, display_name) → dedup to one
    assert len(chrome_entries) == 1
