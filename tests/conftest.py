"""Shared pytest fixtures for deterministic external capability handling."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)

_REAL_CAPABILITY_PROBE_TEST_FILES = {
    "test_autonomous_capability_cli.py",
    "test_autonomous_runtime.py",
    "test_autonomous_stage_execution_capabilities.py",
}


@pytest.fixture(autouse=True)
def stub_external_capability_probe(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Prevent fake Claude scripts from receiving ``mcp list``.

    Most CLI integration tests use executable shell scripts that emulate only
    model invocations. Treating ``mcp list`` as a model call would mutate their
    counters and stage files before the actual invocation.

    Dedicated runtime and stage-execution tests are excluded so they continue
    exercising the real probe implementation.
    """

    test_path = Path(str(request.path))

    if test_path.name in _REAL_CAPABILITY_PROBE_TEST_FILES:
        yield
        return

    def deterministic_probe(
        _self: AutonomousInvocationContext,
        *,
        settings_path: Path | None = None,
        timeout_seconds: float = 12.0,
    ) -> EnvironmentCapabilitySnapshot:
        del settings_path, timeout_seconds

        return EnvironmentCapabilitySnapshot(
            probe_status="unknown",
        )

    monkeypatch.setattr(
        AutonomousInvocationContext,
        "probe_environment_capabilities",
        deterministic_probe,
    )

    yield
