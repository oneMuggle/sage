"""Tests for wave_progress SSE event factory."""
from backend.orchestration.wave_progress import (
    wave_completed_event,
    wave_started_event,
)


def test_wave_started_event_shape():
    evt = wave_started_event(wave_index=0, total_waves=3, task_ids=["t1", "t2"])
    assert evt["state"] == "wave_progress"
    assert evt["wave_phase"] == "started"
    assert evt["wave_index"] == 0
    assert evt["total_waves"] == 3
    assert evt["task_ids"] == ["t1", "t2"]


def test_wave_completed_event_shape():
    evt = wave_completed_event(wave_index=2, total_waves=3, task_ids=["t3"])
    assert evt["state"] == "wave_progress"
    assert evt["wave_phase"] == "completed"
    assert evt["wave_index"] == 2
    assert evt["total_waves"] == 3
    assert evt["task_ids"] == ["t3"]


def test_task_ids_is_copied_list():
    """task_ids in the returned dict must be a new list, not the same object."""
    original = ["a", "b"]
    evt = wave_started_event(wave_index=0, total_waves=1, task_ids=original)
    assert evt["task_ids"] is not original
    assert evt["task_ids"] == original


def test_task_ids_accepts_tuple():
    """task_ids accepts any iterable, not only list."""
    evt = wave_completed_event(wave_index=1, total_waves=2, task_ids=("x", "y"))
    assert evt["task_ids"] == ["x", "y"]
