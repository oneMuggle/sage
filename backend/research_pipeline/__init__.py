"""科研流水线统一状态机（research_pipeline）。

连接 ideation → literature → writing → review → revision → finalize 全链路。
与 ``research_project`` 独立共存，通过 ``project_id`` 关联。
"""

from .checkpoints import (
    MANDATORY_STAGES,
    CheckpointError,
    advance_pipeline,
    confirm_checkpoint,
    confirm_stage_checkpoint,
    create_checkpoint,
    find_current_checkpoint,
    get_latest_checkpoint,
    init_pipeline,
    is_stage_confirmed,
    skip_checkpoint,
    skip_stage_checkpoint,
)
from .integrity_modes import (
    FAILURE_MODE_DESCRIPTIONS,
    FAILURE_MODE_PROMPTS,
    FailureMode,
    IntegrityModesReport,
    ModeCheckResult,
    ModeVerdict,
    build_prompt,
    check_single_mode,
    parse_verdict,
    run_all_modes,
)
from .models import (
    PIPELINE_STAGE_ORDER,
    CheckpointRecord,
    CheckpointStatus,
    PipelineStage,
    PipelineState,
    PipelineStatus,
    make_checkpoint_id,
)
from .pipeline_state_machine import (
    MAX_REVISION_ROUNDS,
    VALID_TRANSITIONS,
    InvalidPipelineTransition,
    get_next_stage,
    next_sequential_stage,
    validate_transition,
)

__all__ = [
    "CheckpointError",
    "CheckpointRecord",
    "CheckpointStatus",
    "FAILURE_MODE_DESCRIPTIONS",
    "FAILURE_MODE_PROMPTS",
    "FailureMode",
    "IntegrityModesReport",
    "InvalidPipelineTransition",
    "MAX_REVISION_ROUNDS",
    "ModeCheckResult",
    "ModeVerdict",
    "PIPELINE_STAGE_ORDER",
    "PipelineStage",
    "PipelineState",
    "PipelineStatus",
    "VALID_TRANSITIONS",
    "advance_pipeline",
    "build_prompt",
    "check_single_mode",
    "confirm_checkpoint",
    "create_checkpoint",
    "get_latest_checkpoint",
    "get_next_stage",
    "init_pipeline",
    "is_stage_confirmed",
    "make_checkpoint_id",
    "next_sequential_stage",
    "parse_verdict",
    "run_all_modes",
    "skip_checkpoint",
    "validate_transition",
]
