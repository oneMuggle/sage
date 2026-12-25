# ruff: noqa: T201
"""Web-fallback launcher: serve the browser UI from the local backend.

Used by both the packaged ``SageWeb.cmd`` (bundled Python) and the developer
``scripts/sage-web.bat``. It mints (or reuses) a local auth token, picks a free
port, waits for ``/health``, then opens the default browser — no curl/node
required (Win7 ships neither).

Usage::

    python -m backend.cli.web [--no-browser] [--browser chrome|firefox|edge|<path>]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
<<<<<<< HEAD
import socket
=======
>>>>>>> origin/main
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Mapping, MutableMapping, Optional, Sequence, Tuple
<<<<<<< HEAD
=======

from backend.cli.web_hosts import (
    build_web_url,
    display_host as _display_host,
    port_is_free as _port_is_free,
)
from backend.config import backend_host
>>>>>>> origin/main

DEFAULT_PORT = 8765
PORT_SEARCH_ATTEMPTS = 10
DEFAULT_HEALTH_TIMEOUT = 30.0
VERSION_TIMEOUT = 3.0


class WebFallbackError(RuntimeError):
    """Raised when the launcher cannot proceed (e.g. missing frontend build)."""


# ── Browser compatibility ────────────────────────────────────────────────────
<<<<<<< HEAD


@dataclass(frozen=True)
class BrowserCandidate:
    """Represents a detected browser with version and compatibility info."""

    id: str  # "chrome" / "firefox" / "edge"
    display_name: str  # "Google Chrome"
    executable: Path  # absolute path
    version: Optional[Tuple[int, ...]]  # parsed version, None if unparseable
    min_version: Tuple[int, ...]  # minimum required version
    compatible: bool  # version >= min_version (False if version is None)


# Minimum browser versions for ES2020 + ES Modules support
_BROWSER_MIN_VERSIONS: Mapping[str, Tuple[int, ...]] = {
    "chrome": (109,),
    "edge": (109,),
    "firefox": (102,),
}

# Windows browser catalog: (id, display_name, relative_path, min_version)
_WINDOWS_BROWSER_CATALOG: Sequence[Tuple[str, str, str, Tuple[int, ...]]] = (
    ("chrome", "Google Chrome", r"Google\Chrome\Application\chrome.exe", (109,)),
    ("edge", "Microsoft Edge", r"Microsoft\Edge\Application\msedge.exe", (109,)),
    ("firefox", "Mozilla Firefox", r"Mozilla Firefox\firefox.exe", (102,)),
)
_WINDOWS_BROWSER_ROOTS = ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")

# macOS browser catalog: (id, display_name, absolute_path, min_version)
_MACOS_BROWSER_CATALOG: Sequence[Tuple[str, str, str, Tuple[int, ...]]] = (
    (
        "chrome",
        "Google Chrome",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        (109,),
    ),
    (
        "edge",
        "Microsoft Edge",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        (109,),
    ),
    (
        "firefox",
        "Mozilla Firefox",
        "/Applications/Firefox.app/Contents/MacOS/firefox",
        (102,),
    ),
)

# Linux browser names for shutil.which
_LINUX_BROWSER_NAMES: Sequence[Tuple[str, str, str, Tuple[int, ...]]] = (
    ("chrome", "Google Chrome", "google-chrome", (109,)),
    ("chrome", "Google Chrome", "google-chrome-stable", (109,)),
    ("chrome", "Chromium", "chromium", (109,)),
    ("chrome", "Chromium", "chromium-browser", (109,)),
    ("edge", "Microsoft Edge", "microsoft-edge", (109,)),
    ("edge", "Microsoft Edge", "microsoft-edge-stable", (109,)),
    ("firefox", "Mozilla Firefox", "firefox", (102,)),
)


def _parse_version(text: str) -> Optional[Tuple[int, ...]]:
    """Extract the first X.Y.Z.W version pattern from text."""
    match = re.search(r"(\d+(?:\.\d+){0,3})", text)
    if not match:
        return None
    parts = match.group(1).split(".")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


_VERSION_DIR_RE = re.compile(r"^(\d+)\.\d+\.\d+\.\d+$")


def _chromium_major_from_version_dirs(exe: Path) -> Optional[int]:
    """Return the major version from sibling ``X.Y.Z.W/`` directories.

    Chromium-based browsers (Chrome, Edge) on Windows keep version
    sub-directories next to the executable.  Scanning them is the only
    safe way to read the version on Windows — invoking
    ``chrome.exe --version`` spawns a GUI window instead of writing to
    stdout.  The same technique is used by
    :func:`backend.tools.browser_cdp.chromium_major_version`.
    """
    try:
        exe_dir = exe.parent
        versions = [
            int(match.group(1))
            for name in os.listdir(exe_dir)
            for match in [_VERSION_DIR_RE.fullmatch(name)]
            if match and (exe_dir / name).is_dir()
        ]
        if versions:
            return max(versions)
    except OSError:
        pass
    return None


def _read_browser_version(
    exe: Path,
    *,
    browser_id: Optional[str] = None,
    runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> Optional[Tuple[int, ...]]:
    """Read browser version.

    On Windows, Chromium-based browsers (Chrome / Edge) are detected via the
    sibling version-directory scan to avoid spawning GUI windows.  Firefox on
    every platform and Chromium on POSIX fall back to ``exe --version``.

    Returns parsed version tuple or None on failure/timeout.
    """
    # Windows + Chromium: directory scan (no spawn).
    if os.name == "nt" and browser_id in ("chrome", "edge"):
        major = _chromium_major_from_version_dirs(exe)
        if major is not None:
            return (major,)

    run_fn = runner or subprocess.run
    try:
        result = run_fn(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT,
        )
        # Chrome/Edge/Firefox all output version to stdout
        output = result.stdout.strip()
        if not output:
            # Some browsers output to stderr
            output = result.stderr.strip()
        return _parse_version(output)
    except (
        subprocess.TimeoutExpired,
        subprocess.SubprocessError,
        OSError,
        ValueError,
    ):
        return None


def _get_windows_candidates(
    environ: Mapping[str, str],
    *,
    exists: Callable[[Path], bool] = Path.exists,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate Windows browser candidates from environment variables."""
    roots = []
    for key in _WINDOWS_BROWSER_ROOTS:
        value = environ.get(key)
        if value:
            roots.append(Path(value))

    candidates = []
    seen_keys: set = set()
    for browser_id, display_name, relative, min_version in _WINDOWS_BROWSER_CATALOG:
        for root in roots:
            path = root / relative
            key = (browser_id, display_name)
            try:
                if exists(path) and key not in seen_keys:
                    candidates.append((browser_id, display_name, path, min_version))
                    seen_keys.add(key)
            except OSError:
                continue
    return candidates


def _get_macos_candidates(
    *,
    exists: Callable[[Path], bool] = Path.exists,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate macOS browser candidates."""
    candidates = []
    for browser_id, display_name, path_str, min_version in _MACOS_BROWSER_CATALOG:
        path = Path(path_str)
        try:
            if exists(path):
                candidates.append((browser_id, display_name, path, min_version))
        except OSError:
            continue
    return candidates


def _get_linux_candidates(
    *,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate Linux browser candidates using shutil.which."""
    candidates = []
    seen_keys: set = set()
    for browser_id, display_name, name, min_version in _LINUX_BROWSER_NAMES:
        path_str = which(name)
        key = (browser_id, display_name)
        if path_str and key not in seen_keys:
            candidates.append((browser_id, display_name, Path(path_str), min_version))
            seen_keys.add(key)
    return candidates


def _get_platform_candidates(
    environ: Mapping[str, str],
    *,
    os_name: Optional[str] = None,
    exists: Callable[[Path], bool] = Path.exists,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate platform-specific browser candidates."""
    platform = os_name or os.name
    if platform == "nt":
        return _get_windows_candidates(environ, exists=exists)
    elif platform == "posix":
        # Try macOS first, then Linux
        macos_candidates = _get_macos_candidates(exists=exists)
        if macos_candidates:
            return macos_candidates
        return _get_linux_candidates(which=which)
    return []


def _make_version_reader() -> Callable[..., Optional[Tuple[int, ...]]]:
    """Return a callable that forwards ``browser_id`` to :func:`_read_browser_version`."""
    def _reader(
        exe: Path, *, browser_id: Optional[str] = None
    ) -> Optional[Tuple[int, ...]]:
        return _read_browser_version(exe, browser_id=browser_id)
    return _reader


def detect_installed_browsers(
    environ: Mapping[str, str],
    *,
    os_name: Optional[str] = None,
    exists: Callable[[Path], bool] = Path.exists,
    which: Callable[[str], Optional[str]] = shutil.which,
    version_reader: Optional[Callable[..., Optional[Tuple[int, ...]]]] = None,
) -> List[BrowserCandidate]:
    """Detect all installed browsers with version and compatibility info.

    Returns a list of BrowserCandidate instances, ordered by preference
    (Chrome > Edge > Firefox).
    """
    # Wrap the reader so browser_id is forwarded — the default reader uses
    # it to choose the right strategy on Windows (directory scan for Chromium).
    default_reader = _make_version_reader()
    read_version = version_reader or default_reader
    candidates = _get_platform_candidates(
        environ, os_name=os_name, exists=exists, which=which
    )

    result = []
    for browser_id, display_name, exe, min_version in candidates:
        version = read_version(exe, browser_id=browser_id)
        compatible = version is not None and version >= min_version
        result.append(
            BrowserCandidate(
                id=browser_id,
                display_name=display_name,
                executable=exe,
                version=version,
                min_version=min_version,
                compatible=compatible,
            )
        )
    return result


# ── URL / port helpers ───────────────────────────────────────────────────────
=======
>>>>>>> origin/main


@dataclass(frozen=True)
class BrowserCandidate:
    """Represents a detected browser with version and compatibility info."""

    id: str  # "chrome" / "firefox" / "edge"
    display_name: str  # "Google Chrome"
    executable: Path  # absolute path
    version: Optional[Tuple[int, ...]]  # parsed version, None if unparseable
    min_version: Tuple[int, ...]  # minimum required version
    compatible: bool  # version >= min_version (False if version is None)


# Minimum browser versions for ES2020 + ES Modules support
_BROWSER_MIN_VERSIONS: Mapping[str, Tuple[int, ...]] = {
    "chrome": (109,),
    "edge": (109,),
    "firefox": (102,),
}

# Windows browser catalog: (id, display_name, relative_path, min_version)
_WINDOWS_BROWSER_CATALOG: Sequence[Tuple[str, str, str, Tuple[int, ...]]] = (
    ("chrome", "Google Chrome", r"Google\Chrome\Application\chrome.exe", (109,)),
    ("edge", "Microsoft Edge", r"Microsoft\Edge\Application\msedge.exe", (109,)),
    ("firefox", "Mozilla Firefox", r"Mozilla Firefox\firefox.exe", (102,)),
)
_WINDOWS_BROWSER_ROOTS = ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")

# macOS browser catalog: (id, display_name, absolute_path, min_version)
_MACOS_BROWSER_CATALOG: Sequence[Tuple[str, str, str, Tuple[int, ...]]] = (
    (
        "chrome",
        "Google Chrome",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        (109,),
    ),
    (
        "edge",
        "Microsoft Edge",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        (109,),
    ),
    (
        "firefox",
        "Mozilla Firefox",
        "/Applications/Firefox.app/Contents/MacOS/firefox",
        (102,),
    ),
)

# Linux browser names for shutil.which
_LINUX_BROWSER_NAMES: Sequence[Tuple[str, str, str, Tuple[int, ...]]] = (
    ("chrome", "Google Chrome", "google-chrome", (109,)),
    ("chrome", "Google Chrome", "google-chrome-stable", (109,)),
    ("chrome", "Chromium", "chromium", (109,)),
    ("chrome", "Chromium", "chromium-browser", (109,)),
    ("edge", "Microsoft Edge", "microsoft-edge", (109,)),
    ("edge", "Microsoft Edge", "microsoft-edge-stable", (109,)),
    ("firefox", "Mozilla Firefox", "firefox", (102,)),
)


def _parse_version(text: str) -> Optional[Tuple[int, ...]]:
    """Extract the first X.Y.Z.W version pattern from text."""
    match = re.search(r"(\d+(?:\.\d+){0,3})", text)
    if not match:
        return None
    parts = match.group(1).split(".")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


_VERSION_DIR_RE = re.compile(r"^(\d+)\.\d+\.\d+\.\d+$")


def _chromium_major_from_version_dirs(exe: Path) -> Optional[int]:
    """Return the major version from sibling ``X.Y.Z.W/`` directories.

    Chromium-based browsers (Chrome, Edge) on Windows keep version
    sub-directories next to the executable.  Scanning them is the only
    safe way to read the version on Windows — invoking
    ``chrome.exe --version`` spawns a GUI window instead of writing to
    stdout.  The same technique is used by
    :func:`backend.tools.browser_cdp.chromium_major_version`.
    """
    try:
        exe_dir = exe.parent
        versions = [
            int(match.group(1))
            for name in os.listdir(exe_dir)
            for match in [_VERSION_DIR_RE.fullmatch(name)]
            if match and (exe_dir / name).is_dir()
        ]
        if versions:
            return max(versions)
    except OSError:
        pass
    return None


def _read_browser_version(
    exe: Path,
    *,
    browser_id: Optional[str] = None,
    runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> Optional[Tuple[int, ...]]:
    """Read browser version.

    On Windows, Chromium-based browsers (Chrome / Edge) are detected via the
    sibling version-directory scan to avoid spawning GUI windows.  Firefox on
    every platform and Chromium on POSIX fall back to ``exe --version``.

    Returns parsed version tuple or None on failure/timeout.
    """
    # Windows + Chromium: directory scan (no spawn).
    if os.name == "nt" and browser_id in ("chrome", "edge"):
        major = _chromium_major_from_version_dirs(exe)
        if major is not None:
            return (major,)

    run_fn = runner or subprocess.run
    try:
        result = run_fn(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT,
        )
        # Chrome/Edge/Firefox all output version to stdout
        output = result.stdout.strip()
        if not output:
            # Some browsers output to stderr
            output = result.stderr.strip()
        return _parse_version(output)
    except (
        subprocess.TimeoutExpired,
        subprocess.SubprocessError,
        OSError,
        ValueError,
    ):
        return None


def _get_windows_candidates(
    environ: Mapping[str, str],
    *,
    exists: Callable[[Path], bool] = Path.exists,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate Windows browser candidates from environment variables."""
    roots = []
    for key in _WINDOWS_BROWSER_ROOTS:
        value = environ.get(key)
        if value:
            roots.append(Path(value))

    candidates = []
    seen_keys: set = set()
    for browser_id, display_name, relative, min_version in _WINDOWS_BROWSER_CATALOG:
        for root in roots:
            path = root / relative
            key = (browser_id, display_name)
            try:
                if exists(path) and key not in seen_keys:
                    candidates.append((browser_id, display_name, path, min_version))
                    seen_keys.add(key)
            except OSError:
                continue
    return candidates


def _get_macos_candidates(
    *,
    exists: Callable[[Path], bool] = Path.exists,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate macOS browser candidates."""
    candidates = []
    for browser_id, display_name, path_str, min_version in _MACOS_BROWSER_CATALOG:
        path = Path(path_str)
        try:
            if exists(path):
                candidates.append((browser_id, display_name, path, min_version))
        except OSError:
            continue
    return candidates


def _get_linux_candidates(
    *,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate Linux browser candidates using shutil.which."""
    candidates = []
    seen_keys: set = set()
    for browser_id, display_name, name, min_version in _LINUX_BROWSER_NAMES:
        path_str = which(name)
        key = (browser_id, display_name)
        if path_str and key not in seen_keys:
            candidates.append((browser_id, display_name, Path(path_str), min_version))
            seen_keys.add(key)
    return candidates


def _get_platform_candidates(
    environ: Mapping[str, str],
    *,
    os_name: Optional[str] = None,
    exists: Callable[[Path], bool] = Path.exists,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Sequence[Tuple[str, str, Path, Tuple[int, ...]]]:
    """Generate platform-specific browser candidates."""
    platform = os_name or os.name
    if platform == "nt":
        return _get_windows_candidates(environ, exists=exists)
    elif platform == "posix":
        # Try macOS first, then Linux
        macos_candidates = _get_macos_candidates(exists=exists)
        if macos_candidates:
            return macos_candidates
        return _get_linux_candidates(which=which)
    return []


def _make_version_reader() -> Callable[..., Optional[Tuple[int, ...]]]:
    """Return a callable that forwards ``browser_id`` to :func:`_read_browser_version`."""
    def _reader(
        exe: Path, *, browser_id: Optional[str] = None
    ) -> Optional[Tuple[int, ...]]:
        return _read_browser_version(exe, browser_id=browser_id)
    return _reader


def detect_installed_browsers(
    environ: Mapping[str, str],
    *,
    os_name: Optional[str] = None,
    exists: Callable[[Path], bool] = Path.exists,
    which: Callable[[str], Optional[str]] = shutil.which,
    version_reader: Optional[Callable[..., Optional[Tuple[int, ...]]]] = None,
) -> List[BrowserCandidate]:
    """Detect all installed browsers with version and compatibility info.

    Returns a list of BrowserCandidate instances, ordered by preference
    (Chrome > Edge > Firefox).
    """
    # Wrap the reader so browser_id is forwarded — the default reader uses
    # it to choose the right strategy on Windows (directory scan for Chromium).
    default_reader = _make_version_reader()
    read_version = version_reader or default_reader
    candidates = _get_platform_candidates(
        environ, os_name=os_name, exists=exists, which=which
    )

    result = []
    for browser_id, display_name, exe, min_version in candidates:
        version = read_version(exe, browser_id=browser_id)
        compatible = version is not None and version >= min_version
        result.append(
            BrowserCandidate(
                id=browser_id,
                display_name=display_name,
                executable=exe,
                version=version,
                min_version=min_version,
                compatible=compatible,
            )
        )
    return result


# ── URL / port helpers ───────────────────────────────────────────────────────
# build_web_url / _display_host / _port_is_free 已拆至 backend.cli.web_hosts，
# 经上方 import 以原名 re-export（既有消费方与测试路径不变）。


def pick_port(
    preferred: int,
    *,
    is_free: Optional[Callable[[int], bool]] = None,
    attempts: int = PORT_SEARCH_ATTEMPTS,
) -> int:
    """Return ``preferred`` if free, else the next free port within ``attempts``."""
    check = is_free or _port_is_free
    for offset in range(attempts):
        candidate = preferred + offset
        if check(candidate):
            return candidate
    raise WebFallbackError(
        f"端口 {preferred}-{preferred + attempts - 1} 均被占用，无法启动网页模式。"
    )


# ── environment ──────────────────────────────────────────────────────────────


def prepare_runtime_env(
    environ: MutableMapping[str, str],
    *,
    is_free: Optional[Callable[[int], bool]] = None,
) -> Tuple[int, str]:
    """Populate *environ* for web mode; return the chosen ``(port, token)``.

    Must be called before importing ``backend.main`` — ``is_web_mode()`` is
    evaluated at import time.
    """
    environ["SAGE_WEB_MODE"] = "1"

    token = environ.get("SAGE_LOCAL_AUTH_TOKEN") or secrets.token_urlsafe(32)
    environ["SAGE_LOCAL_AUTH_TOKEN"] = token

    try:
        preferred = int(environ.get("PYTHON_BACKEND_PORT", DEFAULT_PORT))
    except ValueError:
        preferred = DEFAULT_PORT
    host = backend_host(environ)
    probe = is_free if is_free is not None else (lambda p: _port_is_free(p, host))
    port = pick_port(preferred, is_free=probe)
    environ["PYTHON_BACKEND_PORT"] = str(port)
    environ["BACKEND_URL"] = f"http://{_display_host(host)}:{port}"
    return port, token


# ── frontend build ───────────────────────────────────────────────────────────


def resolve_dist_path(environ: Mapping[str, str]) -> Path:
    """Resolve the ``dist-web`` directory (env override or repo/install default)."""
    override = environ.get("SAGE_WEB_DIST_PATH")
    if override:
        return Path(override)
    # backend/cli/web.py -> parents[2] is the repo root (or resources/ when
    # packaged as .pyc; both hold a sibling dist-web/).
    return Path(__file__).resolve().parents[2] / "dist-web"


def ensure_dist(dist_path: Path) -> None:
    """Raise :class:`WebFallbackError` if the web build is missing."""
    index = dist_path / "index.html"
    if not index.is_file():
        raise WebFallbackError(
            f"未找到网页前端产物：{index}\n"
            "请在源码目录运行 `npm run build:web`，或重新安装 Sage。"
        )


# ── health / browser ─────────────────────────────────────────────────────────


def wait_for_health(
    port: int,
    *,
    host: Optional[str] = None,
    timeout: float = DEFAULT_HEALTH_TIMEOUT,
    interval: float = 0.5,
    opener: Optional[Callable[..., object]] = None,
) -> bool:
    """Poll ``/health`` until it returns 200 or *timeout* elapses.

    Uses urllib rather than curl so it works on a bare Windows 7 box.
    """
    open_fn = opener or urllib.request.urlopen
    health_url = f"http://{_display_host(host)}:{port}/health"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with open_fn(health_url, timeout=2) as response:  # type: ignore[union-attr]
                if getattr(response, "status", 200) == 200:
                    return True
        except (OSError, ValueError):
            pass
        time.sleep(interval)
    return False


# ── Browser preference persistence ──────────────────────────────────────────


def _get_preference_path(environ: Mapping[str, str]) -> Optional[Path]:
    """Return the path to web-browser.json, or None if SAGE_USER_DATA_DIR is unset."""
    user_data = environ.get("SAGE_USER_DATA_DIR")
    if not user_data:
        return None
    return Path(user_data) / "web-browser.json"


def _load_browser_preference(
    environ: Mapping[str, str],
) -> Optional[str]:
    """Load the last-used browser_id from web-browser.json.

    Returns the browser_id string, or None if the file doesn't exist or is invalid.
    """
    path = _get_preference_path(environ)
    if path is None or not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        browser_id = data.get("browser_id")
        if isinstance(browser_id, str):
            return browser_id
        return None
    except (json.JSONDecodeError, OSError, ValueError):
        return None


def _save_browser_preference(
    environ: Mapping[str, str],
    browser_id: str,
) -> bool:
    """Save the browser_id to web-browser.json.

    Returns True if saved successfully, False otherwise.
    """
    path = _get_preference_path(environ)
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "browser_id": browser_id,
            "last_used": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — datetime.UTC is Py 3.11+, win7 runs Py 3.8
        }
        with path.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return True
    except OSError:
        return False


def resolve_browser_preference(
    environ: Mapping[str, str],
    cli_browser: Optional[str] = None,
) -> Optional[str]:
    """Resolve the browser preference, highest priority first.

    1. ``--browser <id|path>`` CLI argument
    2. ``SAGE_WEB_BROWSER`` environment variable
    3. ``${SAGE_USER_DATA_DIR}/web-browser.json`` (last successful launch)

    Returns the browser id or absolute path, or None to auto-detect.
    """
    # Priority order — CLI argument, then environment, then preference file
    if cli_browser:
        return cli_browser
    env_browser = environ.get("SAGE_WEB_BROWSER")
    if env_browser:
        return env_browser
    return _load_browser_preference(environ)


def _launch_browser_app_mode(candidate: BrowserCandidate, url: str) -> subprocess.Popen:
    """Launch browser with app mode (no address bar) for Chrome/Edge."""
    if candidate.id in ("chrome", "edge"):
        # --app= launches in standalone window mode
        args = [str(candidate.executable), f"--app={url}"]
    else:
        # Firefox doesn't support --app, use -new-window
        args = [str(candidate.executable), "-new-window", url]

    return subprocess.Popen(args, close_fds=True)


# ── Explicit-path candidate ──────────────────────────────────────────────

# Substrings matched against the executable *name* (case-insensitive) to
# recognise an explicitly supplied browser — for a "portable/green" Chrome
# living outside the standard install locations. Order matters: more specific
# names are checked first (msedge before edge, chrome before chromium).
_BROWSER_FAMILY_BY_NAME: Sequence[Tuple[str, str, str]] = (
    # (executable fragment, browser_id, display_name)
    ("firefox", "firefox", "Mozilla Firefox"),
    ("msedge", "edge", "Microsoft Edge"),
    ("edge", "edge", "Microsoft Edge"),
    ("chrome", "chrome", "Google Chrome"),
    ("chromium", "chrome", "Google Chrome"),
)


def _browser_family_for_path(path: Path) -> Optional[Tuple[str, str]]:
    """Return ``(browser_id, display_name)`` for an explicit executable path.

    Returns None when the executable name is not a recognised browser — an
    unknown binary is never launched blindly.
    """
    name = path.name.lower()
    for fragment, browser_id, display_name in _BROWSER_FAMILY_BY_NAME:
        if fragment in name:
            return (browser_id, display_name)
    return None


def _candidate_from_path(
    path: Path,
    *,
    version_reader: Optional[Callable[..., Optional[Tuple[int, ...]]]] = None,
) -> Optional[BrowserCandidate]:
    """Build a candidate for an explicitly supplied browser executable.

    A portable ("green") browser installed outside the standard locations is
    invisible to :func:`detect_installed_browsers`; this lets ``--browser
    /path/to/chrome`` use it. The same version gate that detection applies
    still holds — launching an incompatible browser would hand the user
    another white page.

    Returns None when the path is missing or the executable is not a
    recognised browser family.
    """
    if not path.is_absolute() or not path.is_file():
        return None
    family = _browser_family_for_path(path)
    if family is None:
        return None
    browser_id, display_name = family
    min_version = _BROWSER_MIN_VERSIONS[browser_id]
    read_version = version_reader or _make_version_reader()
    version = read_version(path, browser_id=browser_id)
    return BrowserCandidate(
        id=browser_id,
        display_name=display_name,
        executable=path,
        version=version,
        min_version=min_version,
        compatible=version is not None and version >= min_version,
    )


def _match_preference(
    compatible: Sequence[BrowserCandidate],
    preference: Optional[str],
) -> Optional[BrowserCandidate]:
    """Return the compatible candidate matching *preference* (id or absolute path)."""
    if not preference:
        return None
    pref_path = Path(preference)
    if pref_path.is_absolute() and pref_path.exists():
        for candidate in compatible:
            if candidate.executable == pref_path:
                return candidate
    for candidate in compatible:
        if candidate.id == preference:
            return candidate
    return None


def _open_browser_when_ready(
    port: int,
    url: str,
    *,
    cli_browser: Optional[str] = None,
<<<<<<< HEAD
=======
    host: Optional[str] = None,
>>>>>>> origin/main
) -> None:
    """Open the browser after the backend is ready.

    Uses preference resolution (CLI > env > file > auto-detect) and saves the
    preference on a successful launch unless the browser was specified
    explicitly. Never falls back to the OS default browser — on Win7 that is
    IE, which cannot run the SPA bundle.
    """
<<<<<<< HEAD
    if not wait_for_health(port):
=======
    if not wait_for_health(port, host=host):
>>>>>>> origin/main
        print(f"[Sage Web] 后端未在预期时间内就绪，请检查日志。可手动访问：{url}")
        return

    browsers = detect_installed_browsers(os.environ)
    compatible = [b for b in browsers if b.compatible]
    explicit = bool(cli_browser) or bool(os.environ.get("SAGE_WEB_BROWSER"))
    preference = resolve_browser_preference(os.environ, cli_browser)

    ordered: List[BrowserCandidate] = []
    if preference:
        matched = _match_preference(compatible, preference)
        if matched is not None:
            ordered.append(matched)
        else:
            path_candidate = _candidate_from_path(Path(preference))
            if path_candidate is None:
                print(
                    f"[Sage Web] 指定的浏览器 '{preference}' 未找到"
                    "（可用 id：chrome / edge / firefox，或浏览器的完整路径）"
                )
            elif not path_candidate.compatible:
                version_str = (
                    ".".join(str(v) for v in path_candidate.version)
                    if path_candidate.version
                    else "版本未知"
                )
                min_str = ".".join(str(v) for v in path_candidate.min_version)
                print(
                    f"[Sage Web] {path_candidate.display_name} {version_str} "
                    f"版本过低（需 {min_str}+），无法运行 Sage"
                )
            else:
                ordered.append(path_candidate)
    for candidate in compatible:
        if candidate not in ordered:
            ordered.append(candidate)

    for candidate in ordered:
        if _launch_and_save(candidate, url, explicit):
            return

    # No compatible browser found
    if browsers:
        # Have browsers but none compatible
        print("[Sage Web] 未找到兼容的浏览器（需要 Chrome 109+ / Firefox 102+ / Edge 109+）")
        print("[Sage Web] 已检测到以下浏览器：")
        for b in browsers:
            version_str = (
                ".".join(str(v) for v in b.version) if b.version else "版本未知"
            )
            min_str = ".".join(str(v) for v in b.min_version)
            status = "兼容" if b.compatible else f"不兼容（需 {min_str}+）"
            print(f"  - {b.display_name} {version_str} [{status}]")
        print(f"[Sage Web] 请手动访问：{url}")
    else:
        # No browsers detected at all
        print("[Sage Web] 未检测到任何浏览器")
        print("[Sage Web] 请安装 Chrome 109+ / Firefox 102+ / Edge 109+，或手动访问：")
        print(f"  {url}")


def _launch_and_save(
    candidate: BrowserCandidate,
    url: str,
    explicit: bool,
) -> bool:
    """Launch *candidate* in app mode and optionally persist the preference.

    Returns True when the browser was launched.
    """
    try:
        _launch_browser_app_mode(candidate, url)
    except OSError:
        return False
    version_str = (
        ".".join(str(v) for v in candidate.version) if candidate.version else "unknown"
    )
    print(f"[Sage Web] 已使用 {candidate.display_name} {version_str} 打开：{url}")
    # Save preference if not explicitly specified
    if not explicit:
        _save_browser_preference(os.environ, candidate.id)
    return True


# ── Legacy API (backward compatibility) ──────────────────────────────────────


def find_modern_browser(
    environ: Mapping[str, str],
    *,
    exists: Callable[[Path], bool] = Path.exists,
    os_name: Optional[str] = None,
    version_reader: Optional[Callable[[Path], Optional[Tuple[int, ...]]]] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Optional[Tuple[str, Path]]:
    """Return ``(name, path)`` of the first modern browser candidate.

    This is a legacy function for backward compatibility. New code should use
    :func:`detect_installed_browsers` instead.

    A candidate qualifies only when its version meets the per-browser minimum
    (Chrome/Edge 109+, Firefox 102+); an unreadable version counts as
    incompatible. Returns ``None`` when nothing qualifies.
    """
    browsers = detect_installed_browsers(
        environ,
        os_name=os_name,
        exists=exists,
        version_reader=version_reader,
        which=which,
    )
    for candidate in browsers:
        if candidate.compatible:
            return candidate.display_name, candidate.executable
    return None


# ── entry point ──────────────────────────────────────────────────────────────


def _parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m backend.cli.web",
        description="以浏览器模式启动 Sage 本地后端。",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="只启动服务，不自动打开浏览器。",
    )
    parser.add_argument(
        "--browser",
        metavar="ID_OR_PATH",
        help="指定浏览器：chrome|firefox|edge 或完整路径。",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)

    port, token = prepare_runtime_env(os.environ)
    host = backend_host(os.environ)
    dist_path = resolve_dist_path(os.environ)
    try:
        ensure_dist(dist_path)
    except WebFallbackError as exc:
        print(f"[Sage Web] {exc}", file=sys.stderr)
        return 2

    url = build_web_url(port, token, host)
    print(f"[Sage Web] 前端：{dist_path}")
    print(f"[Sage Web] 请在浏览器访问：{url}")
    print("[Sage Web] 按 Ctrl+C 停止服务。")

    if not args.no_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(port, url),
<<<<<<< HEAD
            kwargs={"cli_browser": args.browser},
=======
            kwargs={"cli_browser": args.browser, "host": host},
>>>>>>> origin/main
            daemon=True,
        ).start()

    # Import after the environment is in place so is_web_mode() sees it.
    import uvicorn

    from backend.main import app

    uvicorn.run(app, host=host, port=port, log_config=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
