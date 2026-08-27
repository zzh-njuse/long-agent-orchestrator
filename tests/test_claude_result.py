import json
from pathlib import Path

import pytest

from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunResult,
)

_FIXTURES_DIRECTORY = Path(__file__).parent / "fixtures"


def _run2_api_error_fixture() -> dict[str, object]:
    """真实 Delta Run 2 stage-009 失败 raw response 回归 fixture。"""

    fixture_path = (
        _FIXTURES_DIRECTORY
        / "run2_api_error_too_many_requests_with_permission_denials.json"
    )
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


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

    assert result.failure_kind == "rate_limited"


def test_terminal_api_error_dominates_incidental_permission_denials() -> None:
    # TEST 1 / TEST 9：真实 Delta Run 2 形状。terminal api_error
    # "[Too many requests.]" 是终止原因；permission_denials 只是过程中
    # 的附带事件，绝不能把结果分类成 permission_denied。
    response = _run2_api_error_fixture()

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

    assert result.terminal_reason == "api_error"
    assert result.raw_response.get("permission_denials")
    assert result.failure_kind == "rate_limited"
    assert result.failure_kind != "permission_denied"


def test_generic_api_error_with_incidental_permission_denials() -> None:
    # TEST 6：无明确限流文案的 terminal api_error 附带 permission
    # denial 历史时，仍按 terminal api_error 处理。
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason="api_error",
        errors=["Temporary upstream API error"],
        raw_response={
            "permission_denials": [
                {"tool_name": "Bash"},
            ]
        },
    )

    assert result.failure_kind == "api_error"
    assert result.failure_kind != "permission_denied"


def test_genuine_tool_permission_denial_terminal_remains_permission_denied() -> None:
    # TEST 4：真正以工具权限拒绝为终止原因的调用（terminal cause 不是
    # API failure）保持 permission_denied 语义。
    result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=1,
        is_error=True,
        terminal_reason=None,
        result=(
            "I could not continue because the required Bash command "
            "was denied by the permission system."
        ),
        raw_response={
            "permission_denials": [
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": "npm test"},
                }
            ]
        },
    )

    assert result.failure_kind == "permission_denied"


def test_rate_limit_wording_variants_are_rate_limited() -> None:
    # TEST 2（分类部分）：真实限流文案都必须分类为 rate_limited。
    for wording in (
        "API Error: An error occurred in model serving, error message "
        "is: [Too many requests.]",
        "You are rate limited",
        "modelarts.81101 request rate limited",
        "429 Too Many Requests",
        "Error: 429",
    ):
        result = ClaudeRunResult(
            exit_code=1,
            duration_seconds=1,
            is_error=True,
            terminal_reason="api_error",
            errors=[wording],
        )

        assert result.failure_kind == "rate_limited", wording
