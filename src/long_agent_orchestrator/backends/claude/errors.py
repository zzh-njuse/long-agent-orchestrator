"""Claude Code and Huawei ModelArts error normalization.

Absorbed from the historical ``claude_runner.py`` (Stage A2,
``docs/tasks/harness_backend_a1_a4_implementation_plan.md`` section 2):
the ModelArts code table, the generic rate-limit markers, and the
terminal-cause-over-incidental-denial precedence are frozen adapter
behavior (ADR-0001 §2.4, coupling C2). ``context_limit`` is never
reclassified as transient, and the terminal API failure keeps
precedence over incidental permission-denial history — the motivating
Delta Run 2 incident is recorded at the precedence rule below.
"""

import re

from long_agent_orchestrator.harness_backend import FailureKind

# Generic rate-limit wording in terminal API error text. Huawei MaaS
# code ModelArts.81101 is matched separately above these markers.
_RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "too many requests",
    "rate limited",
    "rate limit exceeded",
)

# A bare "429" must match as a standalone status code, not as digits
# embedded in an unrelated larger number.
_RATE_LIMIT_STATUS_PATTERN = re.compile(r"(?:^|[^0-9])429(?:[^0-9]|$)")

_MODELARTS_CODE_PATTERN = re.compile(r"modelarts\.[0-9]+")

# Huawei MaaS Token Plan error codes mapped onto the shared vocabulary.
_MODELARTS_CODE_KINDS: dict[str, FailureKind] = {
    "modelarts.81019": "api_subscription_invalid",
    "modelarts.81021": "api_account_frozen",
    "modelarts.81022": "api_quota_exhausted",
    "modelarts.81023": "api_account_blocked",
    "modelarts.81101": "rate_limited",
}

_CONTEXT_LIMIT_MARKERS: tuple[str, ...] = (
    "maximum context length",
    "context length exceeded",
    "prompt length",
    "maximum input length",
    "too many input tokens",
    "request is too large",
)


def is_rate_limited_error_text(error_text: str) -> bool:
    """判断错误文案是否为明确的限流失败。"""

    if any(marker in error_text for marker in _RATE_LIMIT_MARKERS):
        return True

    return _RATE_LIMIT_STATUS_PATTERN.search(error_text) is not None


def extract_provider_code(error_text: str) -> str | None:
    """Return the first ModelArts error code found in error text."""

    match = _MODELARTS_CODE_PATTERN.search(error_text)

    if match is None:
        return None

    return match.group(0)


def classify_error_text_failure(error_text: str) -> FailureKind | None:
    """Classify provider error text onto the shared failure vocabulary.

    Returns ``None`` when the text carries no recognized provider
    failure marker; the caller then applies its remaining precedence
    rules (terminal reason, permission denials, exit code).
    """

    if any(marker in error_text for marker in _CONTEXT_LIMIT_MARKERS):
        return "context_limit"

    for code, kind in _MODELARTS_CODE_KINDS.items():
        if code in error_text:
            return kind

    return None
