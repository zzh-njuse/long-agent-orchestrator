"""Controller-owned durable Operator Intervention identities.

Operator Intervention is task-level and workflow-neutral.

This module owns only the immutable intervention intent:

    operator-interventions/INT-NNNNNN/intent.json

It deliberately does not:

- decide where autonomous work should resume;
- clear HUMAN_REQUIRED;
- mutate PLAN / Audit / Requirement state;
- invoke a model;
- interpret operator guidance;
- reset any historical budget.

Later activation/resolution layers may add separate Controller-owned artifacts
beside ``intent.json``. The immutable intent remains the historical authority
for what the human actually supplied and which durable state it observed.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    AutonomousStatus,
    HumanRequiredReason,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

_INTERVENTION_ID_RE = re.compile(
    r"^INT-(?P<number>[0-9]{6})$"
)

_INTERVENTION_DIR_RE = re.compile(
    r"^INT-(?P<number>[0-9]{6})$"
)

type ScalarIdentityValue = (
    str
    | int
    | float
    | bool
    | None
)

type BudgetBaselineValue = int | float


class OperatorInterventionError(
    ValueError
):
    """Base error for Operator Intervention persistence."""


class OperatorInterventionSchemaError(
    OperatorInterventionError
):
    """An intervention artifact does not satisfy its schema."""


class OperatorInterventionIntegrityError(
    OperatorInterventionError
):
    """Persisted intervention identities are inconsistent."""


class OperatorInterventionConflictError(
    OperatorInterventionError
):
    """A reserved intervention identity conflicts with durable state."""


class OperatorInterventionIntentDocument(
    BaseModel
):
    """Immutable human-supplied intervention intent."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = Field(
        default=SCHEMA_VERSION,
    )

    task_id: str = Field(
        min_length=1,
    )

    intervention_id: str = Field(
        pattern=r"^INT-[0-9]{6}$",
    )

    created_at: str = Field(
        min_length=1,
    )

    operator_message: str = Field(
        min_length=1,
    )

    source_status: AutonomousStatus

    source_last_stage_result: str | None = None

    source_failure_kind: str | None = None

    source_human_required_reason: (
        HumanRequiredReason
        | None
    ) = None

    source_human_required_detail: (
        str
        | None
    ) = None

    source_human_required_at: (
        str
        | None
    ) = None

    workflow_identities: dict[
        str,
        ScalarIdentityValue,
    ] = Field(
        default_factory=dict,
    )

    budget_baselines: dict[
        str,
        BudgetBaselineValue,
    ] = Field(
        default_factory=dict,
    )

    @field_validator(
        "task_id",
        "created_at",
        "operator_message",
    )
    @classmethod
    def _require_nonblank(
        cls,
        value: str,
    ) -> str:
        if not value.strip():
            raise ValueError(
                "value must not be blank"
            )

        # Preserve exact operator text. Validation must never
        # normalize or rewrite human guidance.
        return value

    @field_validator(
        "workflow_identities",
    )
    @classmethod
    def _validate_identity_keys(
        cls,
        value: dict[
            str,
            ScalarIdentityValue,
        ],
    ) -> dict[
        str,
        ScalarIdentityValue,
    ]:
        for key in value:
            if not key.strip():
                raise ValueError(
                    "workflow identity keys "
                    "must not be blank"
                )

        return value

    @field_validator(
        "budget_baselines",
        mode="before",
    )
    @classmethod
    def _validate_budget_baselines(
        cls,
        value: object,
    ) -> object:
        if not isinstance(value, dict):
            return value

        for key, baseline in value.items():
            if (
                not isinstance(key, str)
                or not key.strip()
            ):
                raise ValueError(
                    "budget baseline keys "
                    "must not be blank"
                )

            if (
                isinstance(baseline, bool)
                or not isinstance(
                    baseline,
                    (int, float),
                )
            ):
                raise ValueError(
                    "budget baselines must be "
                    "numeric counters, not bool"
                )

            if baseline < 0:
                raise ValueError(
                    "budget baselines must be "
                    "non-negative"
                )

        return value


def operator_interventions_directory(
    task_directory: Path,
) -> Path:
    """Return the task-level intervention ledger root."""

    return (
        task_directory
        / "operator-interventions"
    )


def operator_intervention_directory(
    task_directory: Path,
    intervention_id: str,
) -> Path:
    """Return one intervention identity directory."""

    if (
        _INTERVENTION_ID_RE.fullmatch(
            intervention_id
        )
        is None
    ):
        raise ValueError(
            "intervention_id must use "
            "INT-000001 format"
        )

    return (
        operator_interventions_directory(
            task_directory
        )
        / intervention_id
    )


def operator_intervention_intent_path(
    task_directory: Path,
    intervention_id: str,
) -> Path:
    """Return the immutable intent path."""

    return (
        operator_intervention_directory(
            task_directory,
            intervention_id,
        )
        / "intent.json"
    )


def _persisted_intervention_numbers(
    task_directory: Path,
) -> list[int]:
    """Return every Controller-reserved intervention number.

    The directory identity itself reserves the number. This means a
    crash after directory creation but before intent replacement can
    burn an identity, but that identity is never reused.
    """

    root = (
        operator_interventions_directory(
            task_directory
        )
    )

    if not root.exists():
        return []

    if not root.is_dir():
        raise (
            OperatorInterventionIntegrityError(
                "operator-interventions "
                "exists but is not a directory"
            )
        )

    numbers: list[int] = []

    for candidate in root.iterdir():
        if not candidate.is_dir():
            raise (
                OperatorInterventionIntegrityError(
                    "unexpected non-directory "
                    "entry in intervention ledger: "
                    f"{candidate}"
                )
            )

        match = (
            _INTERVENTION_DIR_RE.fullmatch(
                candidate.name
            )
        )

        if match is None:
            raise (
                OperatorInterventionIntegrityError(
                    "unexpected intervention "
                    "directory name: "
                    f"{candidate.name}"
                )
            )

        numbers.append(
            int(
                match.group(
                    "number"
                )
            )
        )

    if len(numbers) != len(set(numbers)):
        raise (
            OperatorInterventionIntegrityError(
                "duplicate intervention "
                "identity number"
            )
        )

    return numbers


def next_operator_intervention_id(
    task_directory: Path,
) -> str:
    """Preview the next task-global intervention identity.

    The caller must hold the task-level autonomous Controller lock
    across preview + durable persistence.
    """

    numbers = (
        _persisted_intervention_numbers(
            task_directory
        )
    )

    next_number = (
        max(numbers, default=0)
        + 1
    )

    if next_number > 999999:
        raise OperatorInterventionError(
            "Operator Intervention ID "
            "space exhausted"
        )

    return (
        f"INT-{next_number:06d}"
    )


def make_operator_intervention_intent(
    *,
    state: AutonomousState,
    intervention_id: str,
    operator_message: str,
    workflow_identities: (
        dict[
            str,
            ScalarIdentityValue,
        ]
        | None
    ) = None,
    budget_baselines: (
        dict[
            str,
            BudgetBaselineValue,
        ]
        | None
    ) = None,
    created_at: str | None = None,
) -> OperatorInterventionIntentDocument:
    """Capture one immutable intervention intent from current state."""

    try:
        return (
            OperatorInterventionIntentDocument(
                task_id=state.task_id,
                intervention_id=(
                    intervention_id
                ),
                created_at=(
                    created_at
                    if created_at is not None
                    else datetime.now(
                        UTC
                    ).isoformat()
                ),
                operator_message=(
                    operator_message
                ),
                source_status=(
                    state.status
                ),
                source_last_stage_result=(
                    state.last_stage_result
                ),
                source_failure_kind=(
                    state.failure_kind
                ),
                source_human_required_reason=(
                    state
                    .human_required_reason
                ),
                source_human_required_detail=(
                    state
                    .human_required_detail
                ),
                source_human_required_at=(
                    state
                    .human_required_at
                ),
                workflow_identities=(
                    {}
                    if workflow_identities
                    is None
                    else dict(
                        workflow_identities
                    )
                ),
                budget_baselines=(
                    {}
                    if budget_baselines
                    is None
                    else dict(
                        budget_baselines
                    )
                ),
            )
        )
    except ValidationError as exc:
        raise (
            OperatorInterventionSchemaError(
                "invalid Operator "
                "Intervention intent"
            )
        ) from exc


def load_operator_intervention_intent(
    task_directory: Path,
    *,
    intervention_id: str,
    expected_task_id: str,
) -> OperatorInterventionIntentDocument:
    """Load and validate one immutable intervention intent."""

    path = (
        operator_intervention_intent_path(
            task_directory,
            intervention_id,
        )
    )

    try:
        payload = load_json_object(
            path
        )
        document = (
            OperatorInterventionIntentDocument
            .model_validate(
                payload
            )
        )
    except (
        RuntimeJsonError,
        ValidationError,
    ) as exc:
        raise (
            OperatorInterventionSchemaError(
                "invalid Operator "
                "Intervention intent at "
                f"{path}"
            )
        ) from exc

    if document.task_id != expected_task_id:
        raise (
            OperatorInterventionIntegrityError(
                "Operator Intervention "
                "task_id mismatch: "
                f"expected {expected_task_id!r}, "
                f"got {document.task_id!r}"
            )
        )

    if (
        document.intervention_id
        != intervention_id
    ):
        raise (
            OperatorInterventionIntegrityError(
                "Operator Intervention "
                "identity does not match path"
            )
        )

    return document


def persist_reserved_operator_intervention(
    *,
    task_directory: Path,
    document: (
        OperatorInterventionIntentDocument
    ),
) -> OperatorInterventionIntentDocument:
    """Persist one already-assigned intervention identity.

    Replaying the exact same immutable document is idempotent.
    Reusing the same identity for different content fails closed.

    The caller must hold the task-level autonomous Controller lock.
    """

    path = (
        operator_intervention_intent_path(
            task_directory,
            document.intervention_id,
        )
    )

    if path.exists():
        existing = (
            load_operator_intervention_intent(
                task_directory,
                intervention_id=(
                    document.intervention_id
                ),
                expected_task_id=(
                    document.task_id
                ),
            )
        )

        if existing != document:
            raise (
                OperatorInterventionConflictError(
                    "intervention identity "
                    f"{document.intervention_id} "
                    "already contains different "
                    "immutable content"
                )
            )

        return existing

    atomic_write_json(
        path,
        document.model_dump(
            mode="json"
        ),
    )

    persisted = (
        load_operator_intervention_intent(
            task_directory,
            intervention_id=(
                document.intervention_id
            ),
            expected_task_id=(
                document.task_id
            ),
        )
    )

    if persisted != document:
        raise (
            OperatorInterventionIntegrityError(
                "persisted Operator "
                "Intervention intent differs "
                "from source document"
            )
        )

    return persisted


def create_operator_intervention_intent(
    *,
    task_directory: Path,
    state: AutonomousState,
    operator_message: str,
    workflow_identities: (
        dict[
            str,
            ScalarIdentityValue,
        ]
        | None
    ) = None,
    budget_baselines: (
        dict[
            str,
            BudgetBaselineValue,
        ]
        | None
    ) = None,
    created_at: str | None = None,
) -> OperatorInterventionIntentDocument:
    """Allocate and immutably persist one intervention intent.

    The surrounding caller must hold the task-level autonomous lock.
    """

    intervention_id = (
        next_operator_intervention_id(
            task_directory
        )
    )

    document = (
        make_operator_intervention_intent(
            state=state,
            intervention_id=(
                intervention_id
            ),
            operator_message=(
                operator_message
            ),
            workflow_identities=(
                workflow_identities
            ),
            budget_baselines=(
                budget_baselines
            ),
            created_at=created_at,
        )
    )

    return (
        persist_reserved_operator_intervention(
            task_directory=(
                task_directory
            ),
            document=document,
        )
    )


def list_operator_intervention_intents(
    task_directory: Path,
    *,
    expected_task_id: str,
    allow_incomplete_reservations: bool = False,
) -> tuple[
    OperatorInterventionIntentDocument,
    ...,
]:
    """Load all durable intervention intents in identity order.

    A reserved directory without ``intent.json`` is an incomplete
    Controller operation and normally fails closed.

    The activation runtime may explicitly allow empty or atomic-temp-only
    reservations to be skipped as crash-interrupted, permanently burned
    identities. Ordinary readers must not silently ignore them.
    """

    numbers = sorted(
        _persisted_intervention_numbers(
            task_directory
        )
    )

    documents: list[
        OperatorInterventionIntentDocument
    ] = []

    for number in numbers:
        intervention_id = (
            f"INT-{number:06d}"
        )

        path = (
            operator_intervention_intent_path(
                task_directory,
                intervention_id,
            )
        )

        if not path.is_file():
            if allow_incomplete_reservations:
                directory = (
                    operator_intervention_directory(
                        task_directory,
                        intervention_id,
                    )
                )

                try:
                    entries = tuple(
                        directory.iterdir()
                    )
                except OSError as exc:
                    raise (
                        OperatorInterventionIntegrityError(
                            "cannot inspect incomplete "
                            "intervention reservation: "
                            f"{intervention_id}"
                        )
                    ) from exc

                unsafe_entries = tuple(
                    entry
                    for entry in entries
                    if not (
                        entry.is_file()
                        and entry.name.startswith(
                            ".intent.json-"
                        )
                        and entry.name.endswith(
                            ".tmp"
                        )
                    )
                )

                # Empty directories and atomic-write temp files are
                # safe evidence of an intent write interrupted before
                # intent.json became authoritative. The identity stays
                # permanently burned and is never reused.
                if not unsafe_entries:
                    continue

            raise (
                OperatorInterventionIntegrityError(
                    "reserved intervention "
                    "identity is missing "
                    "intent.json: "
                    f"{intervention_id}"
                )
            )

        documents.append(
            load_operator_intervention_intent(
                task_directory,
                intervention_id=(
                    intervention_id
                ),
                expected_task_id=(
                    expected_task_id
                ),
            )
        )

    return tuple(documents)


class OperatorInterventionActivationDocument(
    BaseModel
):
    """Immutable activation of one intervention autonomy epoch.

    The recovery anchor is resolved by a separate Controller-owned
    workflow resolver. It identifies where durable workflow execution
    may safely continue; it does not encode or classify the failure
    that caused human intervention.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = Field(
        default=SCHEMA_VERSION,
    )

    task_id: str = Field(
        min_length=1,
    )

    intervention_id: str = Field(
        pattern=r"^INT-[0-9]{6}$",
    )

    activated_at: str = Field(
        min_length=1,
    )

    recovery_anchor: str = Field(
        min_length=1,
    )

    recovery_identities: dict[
        str,
        ScalarIdentityValue,
    ] = Field(
        default_factory=dict,
    )

    @field_validator(
        "task_id",
        "activated_at",
        "recovery_anchor",
    )
    @classmethod
    def _require_nonblank_activation_value(
        cls,
        value: str,
    ) -> str:
        if not value.strip():
            raise ValueError(
                "value must not be blank"
            )

        return value

    @field_validator(
        "recovery_identities",
    )
    @classmethod
    def _validate_recovery_identity_keys(
        cls,
        value: dict[
            str,
            ScalarIdentityValue,
        ],
    ) -> dict[
        str,
        ScalarIdentityValue,
    ]:
        for key in value:
            if not key.strip():
                raise ValueError(
                    "recovery identity keys "
                    "must not be blank"
                )

        return value


def operator_intervention_activation_path(
    task_directory: Path,
    intervention_id: str,
) -> Path:
    """Return the immutable activation artifact path."""

    return (
        operator_intervention_directory(
            task_directory,
            intervention_id,
        )
        / "activation.json"
    )


def make_operator_intervention_activation(
    *,
    intent: OperatorInterventionIntentDocument,
    recovery_anchor: str,
    recovery_identities: (
        dict[
            str,
            ScalarIdentityValue,
        ]
        | None
    ) = None,
    activated_at: str | None = None,
) -> OperatorInterventionActivationDocument:
    """Build one immutable Controller-resolved activation."""

    try:
        return (
            OperatorInterventionActivationDocument(
                task_id=intent.task_id,
                intervention_id=(
                    intent.intervention_id
                ),
                activated_at=(
                    activated_at
                    if activated_at is not None
                    else datetime.now(
                        UTC
                    ).isoformat()
                ),
                recovery_anchor=(
                    recovery_anchor
                ),
                recovery_identities=(
                    {}
                    if recovery_identities
                    is None
                    else dict(
                        recovery_identities
                    )
                ),
            )
        )
    except ValidationError as exc:
        raise (
            OperatorInterventionSchemaError(
                "invalid Operator "
                "Intervention activation"
            )
        ) from exc


def load_operator_intervention_activation(
    task_directory: Path,
    *,
    intervention_id: str,
    expected_task_id: str,
) -> OperatorInterventionActivationDocument:
    """Load and validate one immutable activation."""

    path = (
        operator_intervention_activation_path(
            task_directory,
            intervention_id,
        )
    )

    try:
        payload = load_json_object(
            path
        )
        document = (
            OperatorInterventionActivationDocument
            .model_validate(
                payload
            )
        )
    except (
        RuntimeJsonError,
        ValidationError,
    ) as exc:
        raise (
            OperatorInterventionSchemaError(
                "invalid Operator "
                "Intervention activation at "
                f"{path}"
            )
        ) from exc

    if document.task_id != expected_task_id:
        raise (
            OperatorInterventionIntegrityError(
                "Operator Intervention "
                "activation task_id mismatch: "
                f"expected {expected_task_id!r}, "
                f"got {document.task_id!r}"
            )
        )

    if (
        document.intervention_id
        != intervention_id
    ):
        raise (
            OperatorInterventionIntegrityError(
                "Operator Intervention "
                "activation identity does "
                "not match path"
            )
        )

    return document


def persist_operator_intervention_activation(
    *,
    task_directory: Path,
    document: (
        OperatorInterventionActivationDocument
    ),
) -> OperatorInterventionActivationDocument:
    """Persist one immutable intervention activation.

    The corresponding immutable intent must already exist.

    Replaying the exact activation is idempotent. A conflicting
    activation for the same intervention fails closed.
    """

    load_operator_intervention_intent(
        task_directory,
        intervention_id=(
            document.intervention_id
        ),
        expected_task_id=(
            document.task_id
        ),
    )

    path = (
        operator_intervention_activation_path(
            task_directory,
            document.intervention_id,
        )
    )

    if path.exists():
        existing = (
            load_operator_intervention_activation(
                task_directory,
                intervention_id=(
                    document.intervention_id
                ),
                expected_task_id=(
                    document.task_id
                ),
            )
        )

        if existing != document:
            raise (
                OperatorInterventionConflictError(
                    "intervention identity "
                    f"{document.intervention_id} "
                    "already contains a "
                    "different activation"
                )
            )

        return existing

    atomic_write_json(
        path,
        document.model_dump(
            mode="json"
        ),
    )

    persisted = (
        load_operator_intervention_activation(
            task_directory,
            intervention_id=(
                document.intervention_id
            ),
            expected_task_id=(
                document.task_id
            ),
        )
    )

    if persisted != document:
        raise (
            OperatorInterventionIntegrityError(
                "persisted Operator "
                "Intervention activation "
                "differs from source document"
            )
        )

    return persisted


def epoch_budget_used(
    intent: OperatorInterventionIntentDocument,
    *,
    counter_name: str,
    current_total: BudgetBaselineValue,
) -> BudgetBaselineValue:
    """Return bounded-autonomy usage since intervention baseline.

    Durable historical counters are never rewritten.

    ``current_total < baseline`` means persisted accounting moved
    backwards and therefore fails closed.
    """

    if not counter_name.strip():
        raise ValueError(
            "counter_name must not be blank"
        )

    if (
        isinstance(current_total, bool)
        or not isinstance(
            current_total,
            (int, float),
        )
        or current_total < 0
    ):
        raise ValueError(
            "current_total must be a "
            "non-negative numeric counter"
        )

    if (
        counter_name
        not in intent.budget_baselines
    ):
        raise (
            OperatorInterventionIntegrityError(
                "intervention has no "
                "budget baseline for "
                f"{counter_name!r}"
            )
        )

    baseline = (
        intent.budget_baselines[
            counter_name
        ]
    )

    if current_total < baseline:
        raise (
            OperatorInterventionIntegrityError(
                "durable budget counter moved "
                "backwards relative to "
                "intervention baseline: "
                f"{counter_name} "
                f"baseline={baseline}, "
                f"current={current_total}"
            )
        )

    return current_total - baseline


__all__ = [
    "BudgetBaselineValue",
    "OperatorInterventionActivationDocument",
    "OperatorInterventionConflictError",
    "OperatorInterventionError",
    "OperatorInterventionIntegrityError",
    "OperatorInterventionIntentDocument",
    "OperatorInterventionSchemaError",
    "ScalarIdentityValue",
    "create_operator_intervention_intent",
    "epoch_budget_used",
    "load_operator_intervention_activation",
    "make_operator_intervention_activation",
    "operator_intervention_activation_path",
    "persist_operator_intervention_activation",
    "list_operator_intervention_intents",
    "load_operator_intervention_intent",
    "make_operator_intervention_intent",
    "next_operator_intervention_id",
    "operator_intervention_directory",
    "operator_intervention_intent_path",
    "operator_interventions_directory",
    "persist_reserved_operator_intervention",
]
