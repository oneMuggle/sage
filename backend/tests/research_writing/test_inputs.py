"""输入装载测试。"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest

from backend.research_writing.inputs import (
    ConflictInputError,
    InputError,
    InvalidInputError,
    NotFoundInputError,
    UnprocessableInputError,
    _resolved_under,
    load_rq_brief,
)


def test_resolved_under_path_traversal():
    from pathlib import Path

    root = Path("/tmp/workspace/.sage")
    with pytest.raises(InvalidInputError, match="越界"):
        _resolved_under(root, "/etc/passwd")


def test_resolved_under_relative_traversal():
    from pathlib import Path

    root = Path("/tmp/workspace/.sage")
    with pytest.raises(InvalidInputError, match="越界"):
        _resolved_under(root, "../../../etc")


def test_load_passport_empty_dir():
    from backend.research_writing.inputs import load_passport

    with pytest.raises(InvalidInputError, match="不能为空"):
        load_passport("", "/tmp/ws")


def test_load_passport_empty_workspace():
    from backend.research_writing.inputs import load_passport

    with pytest.raises(InvalidInputError, match="不能为空"):
        load_passport("/some/path", "")


def test_load_rq_brief_empty_id():
    repo = MagicMock()
    with pytest.raises(InvalidInputError, match="不能为空"):
        load_rq_brief("", repo)


def test_load_rq_brief_invalid_uuid():
    repo = MagicMock()
    with pytest.raises(InvalidInputError, match="无效的"):
        load_rq_brief("not-a-uuid", repo)


def test_load_rq_brief_session_not_found():
    repo = MagicMock()
    repo.get.return_value = None
    with pytest.raises(NotFoundInputError, match="不存在"):
        load_rq_brief(str(uuid.uuid4()), repo)


def test_load_rq_brief_not_finalized():
    session = MagicMock()
    session.brief = None
    repo = MagicMock()
    repo.get.return_value = session

    with pytest.raises(ConflictInputError, match="尚未 finalize"):
        load_rq_brief(str(uuid.uuid4()), repo)


def test_error_hierarchy_status_codes():
    assert InputError.status_code == 422
    assert InvalidInputError.status_code == 400
    assert NotFoundInputError.status_code == 404
    assert ConflictInputError.status_code == 409
    assert UnprocessableInputError.status_code == 422


def test_input_error_is_exception():
    assert issubclass(InputError, Exception)
    assert issubclass(InvalidInputError, InputError)
