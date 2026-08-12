"""Regression coverage for Controller-owned controlled-execution timeout."""

from __future__ import annotations

import inspect

from long_agent_orchestrator.controlled_execution_launcher import (
    run_linux_namespace_command,
)
from long_agent_orchestrator.controlled_execution_service import (
    execute_candidate_controlled_request,
)
from long_agent_orchestrator.timeouts import (
    CONTROLLED_EXECUTION_TIMEOUT_SECONDS,
)


def test_controlled_execution_timeout_is_controller_owned_and_long_running() -> None:
    assert CONTROLLED_EXECUTION_TIMEOUT_SECONDS == 900.0

    launcher_default = inspect.signature(
        run_linux_namespace_command
    ).parameters["timeout_seconds"].default

    service_default = inspect.signature(
        execute_candidate_controlled_request
    ).parameters["timeout_seconds"].default

    assert launcher_default == (
        CONTROLLED_EXECUTION_TIMEOUT_SECONDS
    )
    assert service_default == (
        CONTROLLED_EXECUTION_TIMEOUT_SECONDS
    )
