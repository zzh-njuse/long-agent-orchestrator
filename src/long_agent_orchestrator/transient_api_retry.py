import re
from dataclasses import dataclass
from typing import Final, Protocol

from long_agent_orchestrator.harness_backend import (
    BackendFailure,
    FailureKind,
)


class TransientFailureSignal(Protocol):
    """Structural failure facts the transient policy consumes (C9).

    Neutral retype of the historical ``ClaudeRunResult`` parameter:
    the normalized ``failure_kind`` plus the aggregated provider error
    provenance. Policy stays Controller-side over these normalized
    facts (ADR-0001 §2.5).
    """

    @property
    def failure_kind(self) -> FailureKind | None: ...

    @property
    def error_text(self) -> str: ...


@dataclass(frozen=True)
class TransientApiRetryPolicy:
    """Claude API 瞬时故障的有限重试策略。"""

    delays_seconds: tuple[float, ...] = (5.0, 15.0, 45.0)

    def __post_init__(self) -> None:
        if any(delay < 0 for delay in self.delays_seconds):
            raise ValueError("Retry delays must not be negative")

    @property
    def max_attempts(self) -> int:
        """首次调用加上后续重试的总调用次数。"""

        return 1 + len(self.delays_seconds)


DEFAULT_TRANSIENT_API_RETRY_POLICY: Final[TransientApiRetryPolicy] = (
    TransientApiRetryPolicy()
)


_PERMANENT_API_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "invalid api key",
    "invalid x-api-key",
    "authentication failed",
    "authentication error",
    "authentication_error",
    "authorization failed",
    "authorization error",
    "authorization_error",
    "unauthorized",
    "forbidden",
    "permission denied",
    "missing authentication",
    "invalid bearer token",
    "invalid auth token",
    "credentials are invalid",
)

_HTTP_AUTH_STATUS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[^0-9])(?:http\s*)?(?:status(?:\s+code)?\s*[:=]?\s*)?"
    r"(?:401|403)(?:[^0-9]|$)",
    re.IGNORECASE,
)


def is_transient_backend_failure(
    failure: BackendFailure | None,
) -> bool:
    """Normalized-facts variant (post-review correction, C9).

    Retry policy consumes the normalized ``BackendFailure``: ``None``
    means the attempt completed and is never transient; ``rate_limited``
    always is; plain ``api_error`` is transient unless the provider
    error provenance (``stderr_excerpt`` carries the aggregated error
    text) matches a permanent authentication/authorization marker.
    """

    if failure is None:
        return False

    if failure.kind == "rate_limited":
        return True

    if failure.kind != "api_error":
        return False

    error_text = (failure.stderr_excerpt or "").lower()

    if any(marker in error_text for marker in _PERMANENT_API_ERROR_MARKERS):
        return False

    if _HTTP_AUTH_STATUS_PATTERN.search(error_text):
        return False

    return True


def is_transient_api_failure(result: TransientFailureSignal) -> bool:
    """判断失败是否适合在当前逻辑调用内自动重试。

    限流始终视为瞬时故障。普通 api_error 默认允许重试，但明确的
    认证、密钥和权限错误除外。

    不根据 selected model 或 model not found 文案直接判定为永久错误，
    因为上游路由抖动也可能产生这类误导性错误。
    """

    failure_kind = result.failure_kind

    if failure_kind == "rate_limited":
        return True

    if failure_kind != "api_error":
        return False

    error_text = result.error_text

    if any(marker in error_text for marker in _PERMANENT_API_ERROR_MARKERS):
        return False

    if _HTTP_AUTH_STATUS_PATTERN.search(error_text):
        return False

    return True
