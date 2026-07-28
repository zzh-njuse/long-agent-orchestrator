import pytest

from long_agent_orchestrator.claude_runner import ClaudeRunResult


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            ClaudeRunResult(
                exit_code=0,
                duration_seconds=1,
                is_error=False,
                terminal_reason="completed",
            ),
            None,
        ),
        (
            ClaudeRunResult(
                exit_code=-15,
                duration_seconds=5,
                timed_out=True,
                terminal_reason="timeout",
            ),
            "timeout",
        ),
        (
            ClaudeRunResult(
                exit_code=1,
                duration_seconds=2,
                terminal_reason="max_turns",
                subtype="error_max_turns",
            ),
            "max_turns",
        ),
        (
            ClaudeRunResult(
                exit_code=2,
                duration_seconds=0,
                terminal_reason="budget_exhausted",
                subtype="error_budget_exhausted",
            ),
            "budget_exhausted",
        ),
        (
            ClaudeRunResult(
                exit_code=1,
                duration_seconds=2,
                terminal_reason="invalid_json",
            ),
            "invalid_json",
        ),
        (
            ClaudeRunResult(
                exit_code=1,
                duration_seconds=2,
                terminal_reason="api_error",
            ),
            "api_error",
        ),
        (
            ClaudeRunResult(
                exit_code=1,
                duration_seconds=2,
                raw_response={"permission_denials": ["Bash"]},
            ),
            "permission_denied",
        ),
        (
            ClaudeRunResult(
                exit_code=127,
                duration_seconds=0.1,
            ),
            "process_error",
        ),
    ],
)
def test_failure_kind(
    result: ClaudeRunResult,
    expected: str | None,
) -> None:
    assert result.failure_kind == expected


def test_huawei_subscription_invalid() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=["ModelArts.81019: You have no valid token plan subscription"],
    )

    assert result.failure_kind == "api_subscription_invalid"


def test_huawei_token_plan_frozen() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=["ModelArts.81021: Your Token plan subscription is frozen"],
    )

    assert result.failure_kind == "api_account_frozen"


def test_huawei_token_plan_quota_exhausted() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=["ModelArts.81022: Your Token plan quota has been exhausted"],
    )

    assert result.failure_kind == "api_quota_exhausted"


def test_huawei_token_plan_account_blocked() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=["ModelArts.81023: The account is blocked for token plan"],
    )

    assert result.failure_kind == "api_account_blocked"


def test_huawei_rate_limit_is_retryable() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=[
            "ModelArts.81101: Too many requests, the token usage per minute limit has been reached"
        ],
    )

    assert result.failure_kind == "rate_limited"


def test_huawei_error_code_can_be_nested() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        raw_response={
            "error": {
                "code": "ModelArts.81022",
                "message": "Token plan quota has been exhausted",
            }
        },
    )

    assert result.failure_kind == "api_quota_exhausted"


def test_generic_429_is_not_permanent_quota_exhaustion() -> None:
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=["429 Too Many Requests"],
    )

    assert result.failure_kind == "api_error"
