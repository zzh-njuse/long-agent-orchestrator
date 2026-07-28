from typing import Final

from pydantic import TypeAdapter

from long_agent_orchestrator.task_state import TaskState

_TASK_STATE_ADAPTER = TypeAdapter(TaskState)

RETRYABLE_FAILURE_KINDS: Final[frozenset[str]] = frozenset(
    {
        "timeout",
        "max_turns",
        "rate_limited",
        "api_error",
        "api_quota_exhausted",
        "invalid_json",
    }
)


class TaskRetryError(ValueError):
    """任务当前状态不允许重试。"""


def prepare_retry_state(
    state: TaskState,
) -> TaskState:
    """解除临时故障造成的 blocked 状态。"""

    if state["phase"] != "blocked":
        raise TaskRetryError("Only blocked tasks can be retried")

    blocked_from_phase = state["blocked_from_phase"]

    if blocked_from_phase is None:
        raise TaskRetryError("Blocked task has no source phase")

    failure_kind = state["failure_kind"]

    if failure_kind not in RETRYABLE_FAILURE_KINDS:
        raise TaskRetryError(f"Failure kind is not safely retryable: {failure_kind or 'unknown'}")

    retry_state = {
        **state,
        "phase": blocked_from_phase,
        "run_status": "running",
        "blocked_from_phase": None,
        "failure_kind": None,
        "last_error": None,
        "consecutive_failures": 0,
    }

    return _TASK_STATE_ADAPTER.validate_python(retry_state)
