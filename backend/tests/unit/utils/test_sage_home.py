"""backend.utils.sage_home 单元测试。

锁定 SAGE_HOME 覆盖语义：
- sage_home: SAGE_HOME > ~/.sage（默认不变）
- sage_user_root: SAGE_HOME > SAGE_USER_DATA_DIR > ~/.sage
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.utils.sage_home import ENV_VAR, sage_home, sage_user_root

pytestmark = pytest.mark.unit


class TestSageHome:
    def test_defaults_to_home_dot_sage(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.delenv(ENV_VAR, raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        assert sage_home() == tmp_path / ".sage"

    def test_sage_home_env_overrides(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        custom = tmp_path / "custom-home"
        monkeypatch.setenv(ENV_VAR, str(custom))
        assert sage_home() == custom

    def test_blank_env_falls_back(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setenv(ENV_VAR, "   ")
        monkeypatch.setenv("HOME", str(tmp_path))
        assert sage_home() == tmp_path / ".sage"

    def test_explicit_environ_mapping(self, tmp_path: Path):
        custom = tmp_path / "mapped"
        assert sage_home({"SAGE_HOME": str(custom)}) == custom


class TestSageUserRoot:
    def test_priority_chain(self, tmp_path: Path):
        home_env = {"SAGE_HOME": str(tmp_path / "h"), "SAGE_USER_DATA_DIR": str(tmp_path / "d")}
        assert sage_user_root(home_env) == tmp_path / "h"

        legacy_env = {"SAGE_USER_DATA_DIR": str(tmp_path / "d")}
        assert sage_user_root(legacy_env) == tmp_path / "d"

        assert sage_user_root({}) == Path.home() / ".sage"

    def test_sage_home_wins_with_real_env(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setenv(ENV_VAR, str(tmp_path / "custom"))
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path / "userdata"))
        assert sage_user_root() == tmp_path / "custom"
