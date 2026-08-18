"""Candidate interaction protocol emitted by the independent Phase B Auditor.

Phase B does not write authoritative audit runtime state.

The Auditor may propose:

- implementation-discovered Checks;
- Task-Auditor observations that may later become Evidence;
- requests for Controller-owned runtime execution;
- candidate final dispositions/outcomes for already authoritative Checks;
- completion of the Phase B interaction.

The following identities are deliberately absent from candidate creation fields:

- task_id;
- audit_cycle;
- requirement_revision_id;
- project_snapshot_id;
- evidence_id;
- producer;
- authoritative Phase B check_id.

Those values remain Controller-owned.

This module defines strict candidate JSON only. It does not validate candidates
against the current Audit Cycle, persist runtime artifacts, execute commands, or
grant Requirement verdicts.

Provider-facing schema construction (cross-provider hardening and the
removal of Controller-owned constant echoes such as ``schema_version``)
lives in ``phase_b_provider_schema``; the strict runtime protocol stays
here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    field_validator,
)

from long_agent_orchestrator.audit_plan import (
    CandidateCheckSpec,
)
from long_agent_orchestrator.check_result import (
    CheckDisposition,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceResult,
)

SCHEMA_VERSION = 1

ControlledExecutionMethod = Literal[
    "test_execution",
    "runtime_interaction",
    "measurement",
]


class PhaseBProtocolError(
    ValueError
):
    """Base error for candidate Phase B interaction protocol."""


class PhaseBProtocolSchemaError(
    PhaseBProtocolError
):
    """Candidate Phase B JSON violates the strict structured schema."""


def _nonblank(
    value: str,
    *,
    field_name: str,
) -> str:
    normalized = value.strip()

    if not normalized:
        raise ValueError(
            f"{field_name} must not be blank"
        )

    return normalized


def _validate_check_id(
    value: str,
) -> str:
    import re

    if re.fullmatch(
        r"CHK-[0-9]{6}",
        value,
    ) is None:
        raise ValueError(
            "check_id must use CHK-000001 format"
        )

    return value


def _validate_execution_id(
    value: str,
) -> str:
    import re

    if re.fullmatch(
        r"EXEC-[0-9]{6}",
        value,
    ) is None:
        raise ValueError(
            "execution_id must use "
            "EXEC-000001 format"
        )

    return value


def _validate_evidence_id(
    value: str,
) -> str:
    import re

    if re.fullmatch(
        r"EVID-[0-9]{6}",
        value,
    ) is None:
        raise ValueError(
            "evidence_id must use EVID-000001 format"
        )

    return value


class CandidatePhaseBAddedCheck(
    BaseModel
):
    """Implementation-discovered Check proposal without Controller CHK identity."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    requirement_id: str = Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )

    check_spec: CandidateCheckSpec


class CandidateTaskAuditorObservation(
    BaseModel
):
    """Candidate semantic observation that may later become Task-Auditor Evidence.

    The Check already has to exist in the current-cycle Check universe.
    Evidence identity, producer, audit identity, timestamp, and authoritative
    Requirement binding are intentionally not supplied by the Auditor.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    check_id: str
    evidence_type: Literal[
        "static_inspection",
        "test_execution",
        "runtime_interaction",
        "measurement",
    ]
    result: EvidenceResult

    source_execution_id: (
        str | None
    ) = Field(
        default=None,
        exclude_if=(
            lambda value: value is None
        ),
    )

    summary: str = Field(
        min_length=1,
    )

    details: dict[
        str,
        JsonValue,
    ] = Field(
        default_factory=dict,
    )

    artifacts: tuple[
        str,
        ...
    ] = ()

    @field_validator(
        "check_id",
    )
    @classmethod
    def _check_id_valid(
        cls,
        value: str,
    ) -> str:
        return _validate_check_id(
            value
        )

    @field_validator(
        "source_execution_id",
    )
    @classmethod
    def _source_execution_id_valid(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None

        return _validate_execution_id(
            value
        )

    @field_validator(
        "summary",
    )
    @classmethod
    def _summary_nonblank(
        cls,
        value: str,
    ) -> str:
        return _nonblank(
            value,
            field_name="summary",
        )

    @field_validator(
        "artifacts",
    )
    @classmethod
    def _artifacts_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        normalized: list[str] = []

        for artifact in value:
            normalized.append(
                _nonblank(
                    artifact,
                    field_name="artifact",
                )
            )

        if len(normalized) != len(
            set(normalized)
        ):
            raise ValueError(
                "artifacts must not "
                "contain duplicates"
            )

        return tuple(
            normalized
        )



class CandidateControlledExecutionRequest(
    BaseModel
):
    """Non-authoritative request for Controller-owned execution.

    The Auditor supplies two separate things:

    ``request``
        Natural-language explanation of what behavior should be exercised.

    ``argv``
        A structured candidate command invocation.

    The Controller never translates ``request`` into a command.

    ``argv`` is still non-authoritative and untrusted. A later Controller-owned
    execution boundary mechanically validates it before execution.

    The candidate protocol deliberately provides no shell string, cwd,
    environment variables, stdin payload, timeout control, or product-repo
    write permission.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    check_id: str

    requested_method: (
        ControlledExecutionMethod
    )

    executor: Literal[
        "command"
    ] = "command"

    request: str = Field(
        min_length=1,
    )

    argv: tuple[
        str,
        ...
    ] = Field(
        min_length=1,
    )

    @field_validator(
        "check_id",
    )
    @classmethod
    def _check_id_valid(
        cls,
        value: str,
    ) -> str:
        return _validate_check_id(
            value
        )

    @field_validator(
        "request",
    )
    @classmethod
    def _request_nonblank(
        cls,
        value: str,
    ) -> str:
        return _nonblank(
            value,
            field_name="request",
        )

    @field_validator(
        "argv",
    )
    @classmethod
    def _argv_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        normalized: list[
            str
        ] = []

        for index, argument in enumerate(
            value
        ):
            normalized.append(
                _nonblank(
                    argument,
                    field_name=(
                        f"argv[{index}]"
                    ),
                )
            )

        return tuple(
            normalized
        )


class CandidateCheckResultProposal(
    BaseModel
):
    """Non-authoritative proposal for one existing Check's final Result.

    The authoritative Requirement ID, origin, and check_spec are not accepted
    here. The Controller resolves them from the current Check universe.

    A final Result may be supported either by static-inspection Evidence or by
    controlled-execution-backed Evidence.

    ``execution_id`` is therefore optional at the candidate protocol boundary:

    - static-inspection-only Result -> execution_id is absent / null;
    - execution-backed Result -> execution_id names the immutable Controller
      EXEC identity that produced the supporting Evidence.

    Evidence ownership follows the project ownership rule. For an
    execution-backed Result the Auditor owns only the judgment fields; the
    Controller accounts the authoritative Evidence identities mechanically
    from the current Audit Cycle store (``phase_b_execution_evidence``), so
    ``evidence_ids`` is ignored for those proposals and need not be emitted.
    For a static-inspection-only Result, ``evidence_ids`` remains the
    Auditor's semantic selection among Controller-committed static Evidence.

    The Controller remains responsible for mechanically validating all
    Evidence / EXEC provenance before persistence.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    check_id: str

    disposition: CheckDisposition

    disposition_reason: (
        str | None
    ) = None

    related_check_ids: tuple[
        str,
        ...
    ] = ()

    execution_id: (
        str | None
    ) = Field(
        default=None,
        description=(
            "Immutable Controller EXEC identity when this Result relies on "
            "controlled-execution-backed Evidence. Omit or use null when the "
            "Result relies only on static-inspection Evidence."
        ),
        exclude_if=(
            lambda value: value is None
        ),
    )

    outcome: EvidenceResult | None = None

    evidence_ids: tuple[
        str,
        ...
    ] = Field(
        default=(),
        description=(
            "Semantic Evidence selection for a static-inspection-only "
            "executed Result (execution_id absent). Ignored for "
            "execution-bound Results: the Controller resolves their "
            "authoritative Evidence from the current Audit Cycle, so "
            "execution-bound Results omit this field."
        ),
    )

    @field_validator(
        "check_id",
    )
    @classmethod
    def _check_id_valid(
        cls,
        value: str,
    ) -> str:
        return _validate_check_id(
            value
        )

    @field_validator(
        "disposition_reason",
    )
    @classmethod
    def _reason_valid(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None

        return _nonblank(
            value,
            field_name=(
                "disposition_reason"
            ),
        )

    @field_validator(
        "related_check_ids",
    )
    @classmethod
    def _related_ids_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        if len(value) != len(
            set(value)
        ):
            raise ValueError(
                "related_check_ids must not "
                "contain duplicates"
            )

        for check_id in value:
            _validate_check_id(
                check_id
            )

        return value

    @field_validator(
        "execution_id",
    )
    @classmethod
    def _execution_id_valid(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None

        return _validate_execution_id(
            value
        )

    @field_validator(
        "evidence_ids",
    )
    @classmethod
    def _evidence_ids_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        if len(value) != len(
            set(value)
        ):
            raise ValueError(
                "evidence_ids must not "
                "contain duplicates"
            )

        for evidence_id in value:
            _validate_evidence_id(
                evidence_id
            )

        return value



class CandidatePhaseBTurn(
    BaseModel
):
    """One structured Phase B Auditor → Controller interaction turn.

    A non-terminal turn may batch independent candidate actions.

    A terminal turn contains no actions. The Controller still independently
    decides whether Phase B is actually complete.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    add_check_proposals: tuple[
        CandidatePhaseBAddedCheck,
        ...
    ] = ()

    observations: tuple[
        CandidateTaskAuditorObservation,
        ...
    ] = ()

    execution_requests: tuple[
        CandidateControlledExecutionRequest,
        ...
    ] = ()

    check_result_proposals: tuple[
        CandidateCheckResultProposal,
        ...
    ] = ()

    phase_complete: bool = False

    @field_validator(
        "schema_version",
    )
    @classmethod
    def _schema_version_exact(
        cls,
        value: int,
    ) -> int:
        if value != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        return value



PHASE_B_MAX_ADD_CHECK_PROPOSALS = 2
PHASE_B_MAX_OBSERVATIONS = 8
PHASE_B_MAX_EXECUTION_REQUESTS = 4
PHASE_B_MAX_CHECK_RESULT_PROPOSALS = 10


def candidate_phase_b_turn_json_schema(
) -> dict[
    str,
    object,
]:
    """Return the provider-facing schema for one candidate turn.

    Construction, provider hardening, and Controller-owned echo removal
    live in ``phase_b_provider_schema``; the strict runtime protocol
    (this module) stays authoritative after parsing.
    """

    from long_agent_orchestrator.phase_b_provider_schema import (
        candidate_phase_b_turn_provider_json_schema,
    )

    return (
        candidate_phase_b_turn_provider_json_schema()
    )


def parse_candidate_phase_b_turn(
    payload: object,
) -> CandidatePhaseBTurn:
    """Strictly parse candidate Auditor output without Controller validation."""
    try:
        return (
            CandidatePhaseBTurn
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise PhaseBProtocolSchemaError(
            str(exc)
        ) from exc
