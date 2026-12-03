"""SSE event factory for wave progress notifications.

Produces plain dicts consumed by chat_dispatcher to emit
``state: wave_progress`` events over the SSE stream.
"""
from typing import Any, Dict, List


def wave_started_event(
    wave_index: int,
    total_waves: int,
    task_ids: List[str],
) -> Dict[str, Any]:
    """Build an SSE payload indicating a wave has started."""
    return {
        "state": "wave_progress",
        "wave_phase": "started",
        "wave_index": wave_index,
        "total_waves": total_waves,
        "task_ids": list(task_ids),
    }


def wave_completed_event(
    wave_index: int,
    total_waves: int,
    task_ids: List[str],
) -> Dict[str, Any]:
    """Build an SSE payload indicating a wave has completed."""
    return {
        "state": "wave_progress",
        "wave_phase": "completed",
        "wave_index": wave_index,
        "total_waves": total_waves,
        "task_ids": list(task_ids),
    }
