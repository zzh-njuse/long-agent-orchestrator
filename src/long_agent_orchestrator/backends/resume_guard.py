"""Neutral pre-invocation backend resume compatibility guard (Stage A3).

ADR-0001 §2.6: before resuming a persisted task on a Backend, the
persisted ``backend_id`` must be resolvable by this runtime and the
persisted ``backend_contract_version`` must not be newer than the port
version this runtime supports. Any violation raises the deterministic
``BackendCompatibilityError`` **before** an invocation is started and
**before** any state write — the persisted state and the state-file
bytes stay exactly as they were, no lifecycle transition is claimed,
and no unrelated HUMAN_REQUIRED reason is reused. Legacy archives
missing the additive fields default to ``backend_id="claude"`` /
contract v0 (the only backend that ever wrote those fields) and
proceed normally.
"""

from __future__ import annotations

from typing import Final

from long_agent_orchestrator.backends.registry import (
    known_backend_ids,
)
from long_agent_orchestrator.harness_backend import (
    BackendCompatibilityError,
)

SUPPORTED_BACKEND_CONTRACT_VERSION: Final[int] = 0
"""The backend port contract version this runtime implements (v0)."""


def ensure_backend_resume_compatibility(
    *,
    backend_id: str | None,
    backend_contract_version: int | None,
) -> None:
    """Fail closed on an incompatible persisted backend identity.

    ``None`` values are the legacy-archive shape: the additive A3
    fields are absent, so the only historically possible backend and
    contract version apply and the resume proceeds.
    """

    resolved_backend_id = (
        backend_id if backend_id is not None else "claude"
    )
    resolved_version = (
        backend_contract_version
        if backend_contract_version is not None
        else 0
    )

    if resolved_backend_id not in known_backend_ids():
        raise BackendCompatibilityError(
            "Persisted state was written by unknown backend "
            f"{resolved_backend_id!r}; this runtime supports only "
            f"{sorted(known_backend_ids())}. Refusing to resume: no "
            "invocation was started and the persisted state is "
            "unchanged."
        )

    if resolved_version > SUPPORTED_BACKEND_CONTRACT_VERSION:
        raise BackendCompatibilityError(
            "Persisted state uses backend contract version "
            f"{resolved_version}, newer than the supported version "
            f"{SUPPORTED_BACKEND_CONTRACT_VERSION} (backend "
            f"{resolved_backend_id!r}). Refusing to resume: no "
            "invocation was started and the persisted state is "
            "unchanged."
        )
