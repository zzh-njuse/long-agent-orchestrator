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
"""

from __future__ import annotations

from typing import Literal, cast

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


_PROVIDER_NONBLANK_PATTERN = r"\S"
_PROVIDER_TRIMMED_NONBLANK_PATTERN = (
    r"^\S(?:[\s\S]*\S)?$"
)
_PROVIDER_CHECK_ID_PATTERN = (
    r"^CHK-[0-9]{6}$"
)
_PROVIDER_EXECUTION_ID_PATTERN = (
    r"^EXEC-[0-9]{6}$"
)
_PROVIDER_EVIDENCE_ID_PATTERN = (
    r"^EVID-[0-9]{6}$"
)


def _provider_schema_mapping(
    value: object,
    *,
    context: str,
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise RuntimeError(
            "unexpected Phase B provider schema "
            f"shape at {context}"
        )

    return cast(
        dict[str, object],
        value,
    )


def _provider_definition(
    schema: dict[str, object],
    model_name: str,
) -> dict[str, object]:
    definitions = _provider_schema_mapping(
        schema.get("$defs"),
        context="$defs",
    )

    return _provider_schema_mapping(
        definitions.get(model_name),
        context=f"$defs.{model_name}",
    )


def _provider_property(
    model_schema: dict[str, object],
    field_name: str,
    *,
    context: str,
) -> dict[str, object]:
    properties = _provider_schema_mapping(
        model_schema.get("properties"),
        context=f"{context}.properties",
    )

    return _provider_schema_mapping(
        properties.get(field_name),
        context=(
            f"{context}.properties."
            f"{field_name}"
        ),
    )


def _provider_string_branch(
    field_schema: dict[str, object],
    *,
    context: str,
) -> dict[str, object]:
    if field_schema.get("type") == "string":
        return field_schema

    for keyword in (
        "anyOf",
        "oneOf",
    ):
        branches = field_schema.get(
            keyword
        )

        if not isinstance(
            branches,
            list,
        ):
            continue

        for _index, branch in enumerate(
            branches
        ):
            if (
                isinstance(branch, dict)
                and branch.get("type")
                == "string"
            ):
                return cast(
                    dict[str, object],
                    branch,
                )

    raise RuntimeError(
        "unexpected Phase B provider "
        f"string schema at {context}"
    )


def _harden_provider_string(
    schema: dict[str, object],
    *,
    model_name: str,
    field_name: str,
    pattern: str,
) -> None:
    model_schema = _provider_definition(
        schema,
        model_name,
    )
    field_schema = _provider_property(
        model_schema,
        field_name,
        context=(
            f"$defs.{model_name}"
        ),
    )
    string_schema = (
        _provider_string_branch(
            field_schema,
            context=(
                f"$defs.{model_name}."
                f"{field_name}"
            ),
        )
    )
    string_schema["pattern"] = pattern


def _harden_provider_array(
    schema: dict[str, object],
    *,
    model_name: str,
    field_name: str,
    item_pattern: str | None = None,
    unique: bool = False,
) -> None:
    model_schema = _provider_definition(
        schema,
        model_name,
    )
    field_schema = _provider_property(
        model_schema,
        field_name,
        context=(
            f"$defs.{model_name}"
        ),
    )

    if field_schema.get("type") != "array":
        raise RuntimeError(
            "unexpected Phase B provider "
            "array schema at "
            f"$defs.{model_name}.{field_name}"
        )

    if unique:
        field_schema[
            "uniqueItems"
        ] = True

    if item_pattern is None:
        return

    item_schema = _provider_schema_mapping(
        field_schema.get("items"),
        context=(
            f"$defs.{model_name}."
            f"{field_name}.items"
        ),
    )

    if item_schema.get("type") != "string":
        raise RuntimeError(
            "unexpected Phase B provider "
            "array item schema at "
            f"$defs.{model_name}."
            f"{field_name}.items"
        )

    item_schema[
        "pattern"
    ] = item_pattern


def candidate_phase_b_turn_json_schema(
) -> dict[
    str,
    object,
]:
    """Return provider schema aligned with local structural parsing."""
    schema = (
        CandidatePhaseBTurn
        .model_json_schema()
    )

    root_version = _provider_property(
        schema,
        "schema_version",
        context="CandidatePhaseBTurn",
    )
    root_version["const"] = SCHEMA_VERSION

    for field_name, max_items in (
        (
            "add_check_proposals",
            PHASE_B_MAX_ADD_CHECK_PROPOSALS,
        ),
        (
            "observations",
            PHASE_B_MAX_OBSERVATIONS,
        ),
        (
            "execution_requests",
            PHASE_B_MAX_EXECUTION_REQUESTS,
        ),
        (
            "check_result_proposals",
            PHASE_B_MAX_CHECK_RESULT_PROPOSALS,
        ),
    ):
        field_schema = _provider_property(
            schema,
            field_name,
            context="CandidatePhaseBTurn",
        )

        if field_schema.get("type") != "array":
            raise RuntimeError(
                "unexpected Phase B provider "
                "array schema at "
                f"CandidatePhaseBTurn.{field_name}"
            )

        field_schema["maxItems"] = max_items

    for (
        model_name,
        field_name,
        pattern,
    ) in (
        (
            "CandidateTaskAuditorObservation",
            "check_id",
            _PROVIDER_CHECK_ID_PATTERN,
        ),
        (
            "CandidateTaskAuditorObservation",
            "source_execution_id",
            _PROVIDER_EXECUTION_ID_PATTERN,
        ),
        (
            "CandidateTaskAuditorObservation",
            "summary",
            _PROVIDER_NONBLANK_PATTERN,
        ),
        (
            "CandidateControlledExecutionRequest",
            "check_id",
            _PROVIDER_CHECK_ID_PATTERN,
        ),
        (
            "CandidateControlledExecutionRequest",
            "request",
            _PROVIDER_NONBLANK_PATTERN,
        ),
        (
            "CandidateCheckResultProposal",
            "check_id",
            _PROVIDER_CHECK_ID_PATTERN,
        ),
        (
            "CandidateCheckResultProposal",
            "disposition_reason",
            _PROVIDER_NONBLANK_PATTERN,
        ),
        (
            "CandidateCheckResultProposal",
            "execution_id",
            _PROVIDER_EXECUTION_ID_PATTERN,
        ),
        (
            "CandidateCheckSpec",
            "intent",
            _PROVIDER_NONBLANK_PATTERN,
        ),
    ):
        _harden_provider_string(
            schema,
            model_name=model_name,
            field_name=field_name,
            pattern=pattern,
        )

    for (
        model_name,
        field_name,
        item_pattern,
        unique,
    ) in (
        (
            "CandidateTaskAuditorObservation",
            "artifacts",
            _PROVIDER_TRIMMED_NONBLANK_PATTERN,
            True,
        ),
        (
            "CandidateControlledExecutionRequest",
            "argv",
            _PROVIDER_NONBLANK_PATTERN,
            False,
        ),
        (
            "CandidateCheckResultProposal",
            "related_check_ids",
            _PROVIDER_CHECK_ID_PATTERN,
            True,
        ),
        (
            "CandidateCheckResultProposal",
            "evidence_ids",
            _PROVIDER_EVIDENCE_ID_PATTERN,
            True,
        ),
        (
            "CandidateCheckSpec",
            "covers",
            None,
            True,
        ),
        (
            "CandidateCheckSpec",
            "applies_preconditions",
            None,
            True,
        ),
        (
            "CandidateCheckSpec",
            "verification_constraints",
            None,
            True,
        ),
    ):
        _harden_provider_array(
            schema,
            model_name=model_name,
            field_name=field_name,
            item_pattern=item_pattern,
            unique=unique,
        )

    return schema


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
