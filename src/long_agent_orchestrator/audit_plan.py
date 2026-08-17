"""Controller-owned Phase A Task Audit plan validation and persistence.

The Phase A Auditor proposes candidate check specifications.

The Controller owns:

- Audit Cycle identity;
- Requirement Revision identity;
- Project Snapshot identity;
- authoritative CHK identifiers;
- mechanical Requirement/clause validation;
- structural Phase A coverage validation;
- immutable audit-plan.json persistence.

This module does not:

- invoke the Task Auditor;
- execute checks;
- persist Check Results;
- create Evidence;
- produce Requirement verdicts;
- implement the Verified Gate;
- modify product code.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    load_audit_context,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)
from long_agent_orchestrator.requirement_revision import (
    parse_frozen_requirement_revision,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

_AUDIT_PLAN_FILENAME = "audit-plan.json"

CheckRole = Literal[
    "normal",
    "challenge",
]

PreferredMethod = Literal[
    "static_inspection",
    "test_execution",
    "runtime_interaction",
    "measurement",
]

AuditPlanIssueType = Literal[
    "unknown_requirement",
    "invalid_clause_reference",
    "wrong_clause_field",
    "missing_requirement_plan",
    "missing_clause_coverage",
    "missing_challenge",
    "check_id_mismatch",
    "task_id_mismatch",
    "audit_context_mismatch",
]


class AuditPlanError(ValueError):
    """Base error for Phase A audit-plan runtime operations."""


class AuditPlanSchemaError(
    AuditPlanError
):
    """Candidate or persisted audit-plan JSON violates its strict schema."""


class AuditPlanImmutableError(
    AuditPlanError
):
    """The immutable audit plan already exists for this Audit Cycle."""


class AuditPlanValidationIssue(
    BaseModel
):
    """One mechanically actionable Phase A protocol error."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    requirement_id: str | None = None

    type: AuditPlanIssueType

    clauses: tuple[str, ...] = ()

    check_number: int | None = Field(
        default=None,
        ge=1,
    )

    field_name: str | None = None

    expected: str | None = None

    actual: str | None = None


class AuditPlanValidationError(
    AuditPlanError
):
    """The candidate/final plan violates Requirement-aware protocol rules."""

    def __init__(
        self,
        issues: tuple[
            AuditPlanValidationIssue,
            ...
        ],
    ) -> None:
        if not issues:
            raise ValueError(
                "AuditPlanValidationError requires at least one issue"
            )

        self.issues = issues

        summary = "; ".join(
            issue.type
            + (
                f"[{issue.requirement_id}]"
                if issue.requirement_id
                else ""
            )
            for issue in issues
        )

        super().__init__(
            "audit plan validation failed: "
            + summary
        )


def _validate_schema_version(
    value: int,
) -> int:
    if value != SCHEMA_VERSION:
        raise ValueError(
            f"schema_version must be {SCHEMA_VERSION}"
        )

    return value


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


def _unique_refs(
    refs: tuple[str, ...],
    *,
    field_name: str,
) -> tuple[str, ...]:
    if len(set(refs)) != len(refs):
        raise ValueError(
            f"{field_name} must not contain duplicate clause references"
        )

    return refs


class CandidateCheckSpec(
    BaseModel
):
    """One Phase A Auditor-proposed check without Controller-owned identity."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    covers: tuple[str, ...] = Field(
        min_length=1,
    )

    applies_preconditions: tuple[
        str,
        ...
    ] = ()

    verification_constraints: tuple[
        str,
        ...
    ] = ()

    role: CheckRole

    preferred_method: PreferredMethod

    intent: str = Field(
        min_length=1,
    )

    @field_validator(
        "covers",
    )
    @classmethod
    def _covers_unique(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _unique_refs(
            value,
            field_name="covers",
        )

    @field_validator(
        "applies_preconditions",
    )
    @classmethod
    def _preconditions_unique(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _unique_refs(
            value,
            field_name="applies_preconditions",
        )

    @field_validator(
        "verification_constraints",
    )
    @classmethod
    def _constraints_unique(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        return _unique_refs(
            value,
            field_name="verification_constraints",
        )

    @field_validator(
        "intent",
    )
    @classmethod
    def _intent_nonblank(
        cls,
        value: str,
    ) -> str:
        return _nonblank(
            value,
            field_name="intent",
        )


class CandidateRequirementPlan(
    BaseModel
):
    """Candidate Phase A checks proposed for one Requirement."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    checks: tuple[
        CandidateCheckSpec,
        ...
    ] = Field(
        min_length=1,
    )


class CandidateAuditPlan(
    BaseModel
):
    """Non-authoritative Phase A Auditor proposal.

    It deliberately contains no:

    - task_id;
    - audit_cycle;
    - requirement_revision_id;
    - project_snapshot_id;
    - check_id.

    The Controller injects those identities only after validation succeeds.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    requirements: dict[
        str,
        CandidateRequirementPlan,
    ] = Field(
        default_factory=dict,
    )

    @field_validator(
        "schema_version",
    )
    @classmethod
    def _schema_version_exact(
        cls,
        value: int,
    ) -> int:
        return _validate_schema_version(
            value
        )


class AuditPlanCheck(
    CandidateCheckSpec
):
    """One authoritative Controller-numbered Phase A check."""

    check_id: str = Field(
        pattern=r"^CHK-[0-9]{6}$",
    )


class AuditPlanRequirement(
    BaseModel
):
    """Persisted Phase A checks for one Requirement."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    checks: tuple[
        AuditPlanCheck,
        ...
    ] = Field(
        min_length=1,
    )


class AuditPlanDocument(
    BaseModel
):
    """Immutable Controller-validated audit-plan.json."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    task_id: str = Field(
        min_length=1,
    )

    audit_cycle: int = Field(
        ge=1,
    )

    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )

    project_snapshot_id: str = Field(
        pattern=r"^SNAP-[0-9]{6}$",
    )

    requirements: dict[
        str,
        AuditPlanRequirement,
    ] = Field(
        default_factory=dict,
    )

    @field_validator(
        "schema_version",
    )
    @classmethod
    def _schema_version_exact(
        cls,
        value: int,
    ) -> int:
        return _validate_schema_version(
            value
        )

    @field_validator(
        "task_id",
    )
    @classmethod
    def _task_id_nonblank(
        cls,
        value: str,
    ) -> str:
        return _nonblank(
            value,
            field_name="task_id",
        )

    @model_validator(
        mode="after",
    )
    def _requirement_keys_nonblank(
        self,
    ) -> AuditPlanDocument:
        for requirement_id in self.requirements:
            if not requirement_id.strip():
                raise ValueError(
                    "requirements keys must not be blank"
                )

        return self


def audit_plan_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the immutable Phase A audit-plan path."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _AUDIT_PLAN_FILENAME
    )


def candidate_audit_plan_json_schema(
) -> dict[str, object]:
    """Return the structured-output schema for a Phase A candidate.

    ``schema_version`` is a Controller-known constant, so the
    provider-facing schema omits it: the model never echoes it, and the
    strict Pydantic default refills the value locally after parsing.
    Fails loudly if the emitted Pydantic layout ever changes so the
    echo removal would silently stop applying.
    """

    schema = (
        CandidateAuditPlan
        .model_json_schema()
    )

    properties = schema.get(
        "properties"
    )

    if not isinstance(
        properties,
        dict,
    ):
        raise RuntimeError(
            "unexpected CandidateAuditPlan "
            "provider schema shape at "
            "properties"
        )

    if (
        "schema_version"
        in schema.get(
            "required",
            [],
        )
    ):
        raise RuntimeError(
            "unexpected CandidateAuditPlan "
            "provider schema shape: "
            "schema_version must stay "
            "optional so the provider "
            "schema can omit it"
        )

    if (
        "schema_version"
        not in properties
    ):
        raise RuntimeError(
            "unexpected CandidateAuditPlan "
            "provider schema shape: "
            "schema_version is expected "
            "to exist before being "
            "stripped"
        )

    del properties[
        "schema_version"
    ]

    return schema


def parse_candidate_audit_plan(
    payload: Mapping[
        str,
        object,
    ],
) -> CandidateAuditPlan:
    """Strictly parse one non-authoritative Phase A candidate payload."""

    try:
        return (
            CandidateAuditPlan
            .model_validate(
                dict(payload)
            )
        )
    except ValidationError as exc:
        raise AuditPlanSchemaError(
            str(exc)
        ) from exc


def _allowed_clause_sets(
    requirement: ParsedRequirement,
) -> tuple[
    frozenset[str],
    frozenset[str],
    frozenset[str],
    frozenset[str],
]:
    all_refs = frozenset(
        requirement.clause_refs
    )

    covers = frozenset(
        ref
        for ref in requirement.clause_refs
        if (
            ref == "REQ"
            or ref.startswith("ACC-")
            or ref.startswith("FAIL-")
        )
    )

    preconditions = frozenset(
        ref
        for ref in requirement.clause_refs
        if ref.startswith("PRE-")
    )

    constraints = frozenset(
        ref
        for ref in requirement.clause_refs
        if ref.startswith("VC-")
    )

    return (
        all_refs,
        covers,
        preconditions,
        constraints,
    )


def allowed_check_clause_references(
    requirement: ParsedRequirement,
) -> dict[str, tuple[str, ...]]:
    """Return authoritative clause refs allowed in one Check spec."""
    (
        _,
        covers,
        preconditions,
        constraints,
    ) = _allowed_clause_sets(requirement)

    refs = requirement.clause_refs

    return {
        "covers": tuple(
            ref for ref in refs if ref in covers
        ),
        "applies_preconditions": tuple(
            ref for ref in refs if ref in preconditions
        ),
        "verification_constraints": tuple(
            ref for ref in refs if ref in constraints
        ),
    }


def _check_reference_field(
    *,
    requirement_id: str,
    check_number: int,
    field_name: str,
    refs: tuple[str, ...],
    all_refs: frozenset[str],
    allowed_refs: frozenset[str],
) -> tuple[
    AuditPlanValidationIssue,
    ...
]:
    invalid = tuple(
        ref
        for ref in refs
        if ref not in all_refs
    )

    wrong_field = tuple(
        ref
        for ref in refs
        if (
            ref in all_refs
            and ref not in allowed_refs
        )
    )

    issues: list[
        AuditPlanValidationIssue
    ] = []

    if invalid:
        issues.append(
            AuditPlanValidationIssue(
                requirement_id=(
                    requirement_id
                ),
                type=(
                    "invalid_clause_reference"
                ),
                clauses=invalid,
                check_number=(
                    check_number
                ),
                field_name=field_name,
            )
        )

    if wrong_field:
        issues.append(
            AuditPlanValidationIssue(
                requirement_id=(
                    requirement_id
                ),
                type="wrong_clause_field",
                clauses=wrong_field,
                check_number=(
                    check_number
                ),
                field_name=field_name,
            )
        )

    return tuple(issues)


def validate_check_spec_against_requirement(
    *,
    requirement_id: str,
    check_number: int,
    check: CandidateCheckSpec,
    requirement: ParsedRequirement,
) -> tuple[
    AuditPlanValidationIssue,
    ...
]:
    """Mechanically validate one Check's clause references.

    This is shared by Phase A candidate-plan validation and Controller
    registration of Phase B-added Checks. It validates only the Check's own
    Requirement/clause references. Whole-plan coverage and challenge obligations
    remain Phase A plan-level rules.
    """
    if check_number < 1:
        raise ValueError(
            "check_number must be >= 1"
        )

    if (
        requirement.requirement_id
        != requirement_id
    ):
        raise ValueError(
            "requirement_id does not match "
            "ParsedRequirement identity"
        )

    (
        all_refs,
        covers_refs,
        precondition_refs,
        constraint_refs,
    ) = _allowed_clause_sets(
        requirement
    )

    issues: list[
        AuditPlanValidationIssue
    ] = []

    issues.extend(
        _check_reference_field(
            requirement_id=(
                requirement_id
            ),
            check_number=check_number,
            field_name="covers",
            refs=check.covers,
            all_refs=all_refs,
            allowed_refs=covers_refs,
        )
    )

    issues.extend(
        _check_reference_field(
            requirement_id=(
                requirement_id
            ),
            check_number=check_number,
            field_name=(
                "applies_preconditions"
            ),
            refs=(
                check
                .applies_preconditions
            ),
            all_refs=all_refs,
            allowed_refs=(
                precondition_refs
            ),
        )
    )

    issues.extend(
        _check_reference_field(
            requirement_id=(
                requirement_id
            ),
            check_number=check_number,
            field_name=(
                "verification_constraints"
            ),
            refs=(
                check
                .verification_constraints
            ),
            all_refs=all_refs,
            allowed_refs=(
                constraint_refs
            ),
        )
    )

    return tuple(issues)


def _validate_candidate_against_requirements(
    *,
    candidate: CandidateAuditPlan,
    requirements: Mapping[
        str,
        ParsedRequirement,
    ],
) -> tuple[
    AuditPlanValidationIssue,
    ...
]:
    issues: list[
        AuditPlanValidationIssue
    ] = []

    for requirement_id in sorted(
        candidate.requirements
    ):
        candidate_requirement = (
            candidate.requirements[
                requirement_id
            ]
        )

        requirement = requirements.get(
            requirement_id
        )

        if requirement is None:
            issues.append(
                AuditPlanValidationIssue(
                    requirement_id=(
                        requirement_id
                    ),
                    type="unknown_requirement",
                )
            )
            continue

        for index, check in enumerate(
            candidate_requirement.checks,
            start=1,
        ):
            issues.extend(
                validate_check_spec_against_requirement(
                    requirement_id=(
                        requirement_id
                    ),
                    check_number=index,
                    check=check,
                    requirement=requirement,
                )
            )

    for requirement_id in sorted(
        requirements
    ):
        requirement = requirements[
            requirement_id
        ]

        if requirement.verification not in {
            "auto",
            "hybrid",
        }:
            continue

        requirement_plan = (
            candidate.requirements.get(
                requirement_id
            )
        )

        if requirement_plan is None:
            issues.append(
                AuditPlanValidationIssue(
                    requirement_id=(
                        requirement_id
                    ),
                    type=(
                        "missing_requirement_plan"
                    ),
                )
            )
            continue

        required_coverage = tuple(
            ref
            for ref in requirement.clause_refs
            if (
                ref == "REQ"
                or ref.startswith("ACC-")
                or ref.startswith("FAIL-")
            )
        )

        planned_coverage = {
            ref
            for check in requirement_plan.checks
            for ref in check.covers
        }

        missing_coverage = tuple(
            ref
            for ref in required_coverage
            if ref not in planned_coverage
        )

        if missing_coverage:
            issues.append(
                AuditPlanValidationIssue(
                    requirement_id=(
                        requirement_id
                    ),
                    type=(
                        "missing_clause_coverage"
                    ),
                    clauses=(
                        missing_coverage
                    ),
                )
            )

        if not any(
            check.role == "challenge"
            for check in requirement_plan.checks
        ):
            issues.append(
                AuditPlanValidationIssue(
                    requirement_id=(
                        requirement_id
                    ),
                    type="missing_challenge",
                )
            )

    return tuple(issues)


def _candidate_from_document(
    plan: AuditPlanDocument,
) -> CandidateAuditPlan:
    return CandidateAuditPlan(
        schema_version=(
            plan.schema_version
        ),
        requirements={
            requirement_id: (
                CandidateRequirementPlan(
                    checks=tuple(
                        CandidateCheckSpec(
                            covers=check.covers,
                            applies_preconditions=(
                                check
                                .applies_preconditions
                            ),
                            verification_constraints=(
                                check
                                .verification_constraints
                            ),
                            role=check.role,
                            preferred_method=(
                                check
                                .preferred_method
                            ),
                            intent=check.intent,
                        )
                        for check in (
                            requirement_plan
                            .checks
                        )
                    )
                )
            )
            for (
                requirement_id,
                requirement_plan,
            ) in plan.requirements.items()
        },
    )


def _validate_check_ids(
    plan: AuditPlanDocument,
) -> tuple[
    AuditPlanValidationIssue,
    ...
]:
    issues: list[
        AuditPlanValidationIssue
    ] = []

    next_number = 1

    for requirement_id in sorted(
        plan.requirements
    ):
        requirement_plan = (
            plan.requirements[
                requirement_id
            ]
        )

        for check in requirement_plan.checks:
            expected = (
                f"CHK-{next_number:06d}"
            )

            if check.check_id != expected:
                issues.append(
                    AuditPlanValidationIssue(
                        requirement_id=(
                            requirement_id
                        ),
                        type=(
                            "check_id_mismatch"
                        ),
                        expected=expected,
                        actual=check.check_id,
                    )
                )

            next_number += 1

    return tuple(issues)


def create_audit_plan(
    *,
    task_id: str,
    task_directory: Path,
    audit_cycle: int,
    candidate: CandidateAuditPlan,
) -> AuditPlanDocument:
    """Validate and persist one immutable Controller-owned Phase A plan."""

    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    issues = (
        _validate_candidate_against_requirements(
            candidate=candidate,
            requirements=requirements,
        )
    )

    if issues:
        raise AuditPlanValidationError(
            issues
        )

    next_check_number = 1

    persisted_requirements: dict[
        str,
        AuditPlanRequirement,
    ] = {}

    for requirement_id in sorted(
        candidate.requirements
    ):
        candidate_requirement = (
            candidate.requirements[
                requirement_id
            ]
        )

        checks: list[
            AuditPlanCheck
        ] = []

        for check in (
            candidate_requirement.checks
        ):
            check_id = (
                f"CHK-{next_check_number:06d}"
            )
            next_check_number += 1

            checks.append(
                AuditPlanCheck(
                    check_id=check_id,
                    covers=check.covers,
                    applies_preconditions=(
                        check
                        .applies_preconditions
                    ),
                    verification_constraints=(
                        check
                        .verification_constraints
                    ),
                    role=check.role,
                    preferred_method=(
                        check.preferred_method
                    ),
                    intent=check.intent,
                )
            )

        persisted_requirements[
            requirement_id
        ] = AuditPlanRequirement(
            checks=tuple(checks)
        )

    try:
        plan = AuditPlanDocument(
            schema_version=SCHEMA_VERSION,
            task_id=task_id,
            audit_cycle=audit_cycle,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
            project_snapshot_id=(
                context
                .project_snapshot_id
            ),
            requirements=(
                persisted_requirements
            ),
        )
    except ValidationError as exc:
        raise AuditPlanSchemaError(
            str(exc)
        ) from exc

    target = audit_plan_path(
        task_directory,
        audit_cycle,
    )

    if target.exists():
        raise AuditPlanImmutableError(
            "audit plan is immutable and "
            f"already exists: {target}"
        )

    atomic_write_json(
        target,
        plan.model_dump(
            mode="json"
        ),
    )

    return plan


def load_audit_plan(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> AuditPlanDocument:
    """Load and mechanically revalidate one persisted Phase A audit plan."""

    target = audit_plan_path(
        task_directory,
        audit_cycle,
    )

    try:
        payload = load_json_object(
            target
        )
    except RuntimeJsonError as exc:
        raise AuditPlanSchemaError(
            str(exc)
        ) from exc

    try:
        plan = (
            AuditPlanDocument
            .model_validate(payload)
        )
    except ValidationError as exc:
        raise AuditPlanSchemaError(
            str(exc)
        ) from exc

    normalized_task_id = _nonblank(
        expected_task_id,
        field_name="expected_task_id",
    )

    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    context_issues: list[
        AuditPlanValidationIssue
    ] = []

    if plan.task_id != normalized_task_id:
        context_issues.append(
            AuditPlanValidationIssue(
                type="task_id_mismatch",
                field_name="task_id",
                expected=normalized_task_id,
                actual=plan.task_id,
            )
        )

    if plan.audit_cycle != audit_cycle:
        context_issues.append(
            AuditPlanValidationIssue(
                type=(
                    "audit_context_mismatch"
                ),
                field_name="audit_cycle",
                expected=str(audit_cycle),
                actual=str(
                    plan.audit_cycle
                ),
            )
        )

    if (
        plan.requirement_revision_id
        != context.requirement_revision_id
    ):
        context_issues.append(
            AuditPlanValidationIssue(
                type=(
                    "audit_context_mismatch"
                ),
                field_name=(
                    "requirement_revision_id"
                ),
                expected=(
                    context
                    .requirement_revision_id
                ),
                actual=(
                    plan
                    .requirement_revision_id
                ),
            )
        )

    if (
        plan.project_snapshot_id
        != context.project_snapshot_id
    ):
        context_issues.append(
            AuditPlanValidationIssue(
                type=(
                    "audit_context_mismatch"
                ),
                field_name=(
                    "project_snapshot_id"
                ),
                expected=(
                    context
                    .project_snapshot_id
                ),
                actual=(
                    plan
                    .project_snapshot_id
                ),
            )
        )

    if context_issues:
        raise AuditPlanValidationError(
            tuple(context_issues)
        )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    candidate = _candidate_from_document(
        plan
    )

    issues = list(
        _validate_candidate_against_requirements(
            candidate=candidate,
            requirements=requirements,
        )
    )

    issues.extend(
        _validate_check_ids(
            plan
        )
    )

    if issues:
        raise AuditPlanValidationError(
            tuple(issues)
        )

    return plan
