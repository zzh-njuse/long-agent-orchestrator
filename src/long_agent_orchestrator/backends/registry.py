"""Backend registry — the sole concrete-adapter composition root.

ADR-0001 §2.5 freezes this boundary: this is the only module permitted
to import concrete backend adapters. Every Controller/runtime module
(``cli.py``, ``autonomous_runtime.py``, the Controller-side invoker,
and everything downstream) resolves a backend through this registry's
neutral interface and types against ``harness_backend`` only — never
``backends.claude.*``, never the legacy runner modules. A static
import guard (Stage A4) mechanically enforces the allowlist.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.backends.claude.backend import (
    ClaudeBackend,
)
from long_agent_orchestrator.backends.claude.effort import (
    CLAUDE_EFFORT_LEVELS,
    DEFAULT_CLAUDE_EFFORT,
)
from long_agent_orchestrator.backends.claude.probe import (
    probe_environment_capabilities,
)
from long_agent_orchestrator.harness_backend import (
    BackendId,
    HarnessBackend,
)

DEFAULT_BACKEND_ID: BackendId = "claude"
"""The default (and currently only real) backend identifier."""

DEFAULT_BACKEND_EFFORT: str = DEFAULT_CLAUDE_EFFORT
"""The default backend's default effort level (opaque string in core)."""

_KNOWN_BACKEND_IDS: frozenset[BackendId] = frozenset(
    {DEFAULT_BACKEND_ID},
)


def known_backend_ids() -> frozenset[BackendId]:
    """Backend ids this runtime can resolve (resume-guard membership)."""

    return _KNOWN_BACKEND_IDS


def default_backend_effort_levels() -> tuple[str, ...]:
    """Effort vocabulary declared by the default backend's capabilities.

    Core passes effort opaquely (ADR-0001 §2.5); the user-facing CLI
    ``--effort`` choices preserve their historical values by reading
    the declared vocabulary here instead of importing the adapter.
    """

    return tuple(CLAUDE_EFFORT_LEVELS)


def probe_default_backend_environment(
    *,
    executable: str,
    working_directory: Path,
    settings_path: Path | None = None,
    timeout_seconds: float = 12.0,
) -> EnvironmentCapabilitySnapshot:
    """The default backend's optional environment observation (C12).

    Delegates straight to the adapter's probe without constructing a
    backend, so probing never creates run-log directories. Failures
    are represented in the returned snapshot (fail-open).
    """

    return probe_environment_capabilities(
        executable=executable,
        working_directory=working_directory,
        settings_path=settings_path,
        timeout_seconds=timeout_seconds,
    )


def resolve_backend(
    backend_id: BackendId,
    *,
    working_directory: Path,
    run_directory: Path,
    executable: str = "claude",
    timeout_seconds: float = 300,
) -> HarnessBackend:
    """Compose the concrete adapter named by ``backend_id``.

    The returned object is typed on the neutral port; callers must not
    narrow it to a concrete class.
    """

    if backend_id not in _KNOWN_BACKEND_IDS:
        raise ValueError(
            f"Unknown backend_id: {backend_id!r} "
            f"(known: {sorted(_KNOWN_BACKEND_IDS)})"
        )

    if backend_id == DEFAULT_BACKEND_ID:
        return ClaudeBackend(
            working_directory=working_directory,
            run_directory=run_directory,
            executable=executable,
            timeout_seconds=timeout_seconds,
        )

    raise ValueError(
        f"Backend known but not constructible: {backend_id!r}"
    )
