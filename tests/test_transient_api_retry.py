import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunResult,
)
from long_agent_orchestrator.transient_api_retry import (
    DEFAULT_TRANSIENT_API_RETRY_POLICY,
    TransientApiRetryPolicy,
    is_transient_api_failure,
)

_RUN2_FIXTURE_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "run2_api_error_too_many_requests_with_permission_denials.json"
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


def test_run2_terminal_api_error_with_denials_is_transient() -> None:
    # TEST 1（transient 部分）/ TEST 9：真实 Delta Run 2 raw response。
    # terminal api_error 必须压过附带 permission_denials，进入现有
    # bounded transient retry，而不是被当成 permanent permission_denied。
    response = json.loads(_RUN2_FIXTURE_PATH.read_text(encoding="utf-8"))

    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=2161.9,
        is_error=bool(response.get("is_error", False)),
        terminal_reason=str(response.get("terminal_reason")),
        subtype=str(response.get("subtype")),
        session_id=str(response.get("session_id")),
        num_turns=int(response.get("num_turns") or 0),
        result=str(response.get("result")),
        raw_response=response,
    )

    assert result.failure_kind != "permission_denied"
    assert result.failure_kind in {"rate_limited", "api_error"}
    assert is_transient_api_failure(result) is True


def test_too_many_requests_wording_is_transient() -> None:
    # TEST 2：真实案例文案 "Too many requests" 必须识别为 transient。
    result = _failure(
        errors=[
            "API Error: An error occurred in model serving, "
            "error message is: [Too many requests.]"
        ],
    )

    assert result.failure_kind == "rate_limited"
    assert is_transient_api_failure(result) is True


@pytest.mark.parametrize(
    "message",
    [
        "HTTP 401 Unauthorized",
        "status code: 403",
        "Invalid API key",
        "Authentication failed",
    ],
)
def test_auth_failures_with_incidental_denials_stay_permanent(
    message: str,
) -> None:
    # TEST 5 补充：真实认证/授权 terminal failure 即使附带 permission
    # denial 历史也不能变成 transient。
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1.0,
        is_error=True,
        terminal_reason="api_error",
        subtype="error_api",
        errors=[message],
        raw_response={
            "permission_denials": [
                {"tool_name": "Bash"},
            ]
        },
    )

    assert result.failure_kind == "api_error"
    assert is_transient_api_failure(result) is False
