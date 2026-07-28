from collections.abc import Sequence

import pytest

from long_agent_orchestrator.claude_runner import ClaudeRunResult
from long_agent_orchestrator.transient_api_retry import (
    DEFAULT_TRANSIENT_API_RETRY_POLICY,
    TransientApiRetryPolicy,
    is_transient_api_failure,
)


def _failure(
    *,
    terminal_reason: str = "api_error",
    subtype: str = "error_api",
    errors: Sequence[str] = (),
) -> ClaudeRunResult:
    return ClaudeRunResult(
        exit_code=1,
        duration_seconds=1.0,
        is_error=True,
        terminal_reason=terminal_reason,
        subtype=subtype,
        errors=list(errors),
    )


def test_default_policy_has_three_retries() -> None:
    policy = DEFAULT_TRANSIENT_API_RETRY_POLICY

    assert policy.delays_seconds == (5.0, 15.0, 45.0)
    assert policy.max_attempts == 4


def test_policy_rejects_negative_delay() -> None:
    with pytest.raises(ValueError, match="must not be negative"):
        TransientApiRetryPolicy(delays_seconds=(1.0, -1.0))


def test_rate_limit_is_transient() -> None:
    result = _failure(errors=["modelarts.81101 request rate limited"])

    assert result.failure_kind == "rate_limited"
    assert is_transient_api_failure(result) is True


def test_generic_api_error_is_transient() -> None:
    result = _failure(errors=["Temporary upstream API error"])

    assert result.failure_kind == "api_error"
    assert is_transient_api_failure(result) is True


def test_temporary_selected_model_error_is_retryable() -> None:
    result = _failure(
        errors=[
            "There's an issue with the selected model "
            "(nvidia-shim/glm-5.2). It may not exist."
        ]
    )

    assert result.failure_kind == "api_error"
    assert is_transient_api_failure(result) is True


@pytest.mark.parametrize(
    "message",
    [
        "HTTP 401 Unauthorized",
        "status code: 403",
        "Invalid API key",
        "Authentication failed",
        "Forbidden",
        "Permission denied",
        "Invalid bearer token",
    ],
)
def test_authentication_and_permission_errors_are_not_transient(
    message: str,
) -> None:
    result = _failure(errors=[message])

    assert result.failure_kind == "api_error"
    assert is_transient_api_failure(result) is False


@pytest.mark.parametrize(
    ("terminal_reason", "subtype"),
    [
        ("timeout", "error_timeout"),
        ("max_turns", "error_max_turns"),
        ("invalid_json", "error_invalid_json"),
        ("process_error", "error_process_start"),
    ],
)
def test_non_api_failures_are_not_transient(
    terminal_reason: str,
    subtype: str,
) -> None:
    result = _failure(
        terminal_reason=terminal_reason,
        subtype=subtype,
    )

    assert is_transient_api_failure(result) is False
