"""Candidate and Controller-validated whole-cycle Task Audit Result.

The Task Auditor owns the semantic automated Requirement verdict.

The Controller does not reinterpret natural-language Requirement meaning.
Instead, this module mechanically constrains candidate verdicts against:

- the authoritative Requirement set;
- current Audit Cycle identity;
- current Project Snapshot;
- immutable Check Results;
- immutable Evidence;
- normative clause coverage;
- Preconditions used by considered Checks;
- Verification Constraints;
- the executed challenge obligation;
- contradictory Evidence inside the automatic audit
  authority window;
- material uncertainty.

This phase constructs an authoritative ``AuditResultDocument`` in memory only.

It deliberately does not:

- persist ``audit-result.json``;
- mutate ``requirement-state.json``;
- perform human verification;
- decide task completion.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from long_agent_orchestrator.audit_plan import (
    _allowed_clause_sets as _audit_plan_allowed_clause_sets,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceDocument,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.phase_b_candidate_digest import (
    canonical_phase_b_payload_digest,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)

SCHEMA_VERSION = 1

AutomatedVerdict = Literal[
    "verified",
    "confirmed_gap",
    "insufficient_evidence",
    "not_required",
]

EvidenceExclusionReason = Literal[
    "invalid_preconditions",
    "verification_error",
    "not_applicable",
]

_SHA256_PATTERN = (
    r"^sha256:[0-9a-f]{64}$"
)

_REQUIREMENT_ID_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
)

_CHECK_ID_PATTERN = (
    r"^CHK-[0-9]{6}$"
)

_EVIDENCE_ID_PATTERN = (
    r"^EVID-[0-9]{6}$"
)


class AuditResultError(
    ValueError
):
    """Base error for whole-cycle Audit Result operations."""


class AuditResultSchemaError(
    AuditResultError
):
    """Candidate or authoritative Audit Result violates its strict schema."""


@dataclass(
    frozen=True,
    slots=True,
)
class AuditResultValidationIssue:
    """One mechanical Controller rejection reason."""

    type: str

    requirement_id: str | None = None

    artifact_id: str | None = None

    detail: str | None = None


# Upper bound for one issue detail inside an error summary. Summaries feed
# prompts and logs, so a pathological detail must never become an
# unbounded dump; truncation is deterministic.
_ISSUE_DETAIL_SUMMARY_LIMIT = (
    160
)


def _issue_detail_summary(
    detail: str,
) -> str:
    """Render one issue detail compactly and deterministically."""

    normalized = (
        " ".join(
            detail.split()
        )
    )

    if (
        len(
            normalized
        )
        > _ISSUE_DETAIL_SUMMARY_LIMIT
    ):
        return (
            normalized[
                :_ISSUE_DETAIL_SUMMARY_LIMIT
            ]
            + "..."
        )

    return normalized


class AuditResultValidationError(
    AuditResultError
):
    """Candidate Requirement verdicts fail Controller validation."""

    def __init__(
        self,
        issues: tuple[
            AuditResultValidationIssue,
            ...
        ],
    ) -> None:
        if not issues:
            raise ValueError(
                "AuditResultValidationError "
                "requires at least one issue"
            )

        self.issues = issues

        summary = "; ".join(
            (
                issue.type
                + (
                    f"[{issue.requirement_id}]"
                    if issue.requirement_id
                    else ""
                )
                + (
                    f"[{issue.artifact_id}]"
                    if issue.artifact_id
                    else ""
                )
                + (
                    "{"
                    + _issue_detail_summary(
                        issue.detail,
                    )
                    + "}"
                    if issue.detail
                    else ""
                )
            )
            for issue in issues
        )

        super().__init__(
            "Audit Result validation failed: "
            + summary
        )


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


def _unique_strings(
    value: tuple[
        str,
        ...
    ],
    *,
    field_name: str,
) -> tuple[
    str,
    ...
]:
    normalized = tuple(
        _nonblank(
            item,
            field_name=field_name,
        )
        for item in value
    )

    if (
        len(
            normalized
        )
        != len(
            set(
                normalized
            )
        )
    ):
        raise ValueError(
            f"{field_name} must not contain duplicates"
        )

    return normalized


class CandidateVerificationConstraintResult(
    BaseModel
):
    """Auditor proposal for one authoritative VC clause."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    satisfied: bool

    evidence_ids: tuple[
        str,
        ...
    ] = ()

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
        normalized = _unique_strings(
            value,
            field_name="evidence_ids",
        )

        for evidence_id in normalized:
            import re

            if (
                re.fullmatch(
                    _EVIDENCE_ID_PATTERN,
                    evidence_id,
                )
                is None
            ):
                raise ValueError(
                    "evidence_ids must use "
                    "EVID-000001 format"
                )

        return normalized

    @model_validator(
        mode="after",
    )
    def _satisfied_requires_evidence(
        self,
    ) -> CandidateVerificationConstraintResult:
        if (
            self.satisfied
            and not self.evidence_ids
        ):
            raise ValueError(
                "satisfied Verification Constraint "
                "requires Evidence"
            )

        return self


class CandidateEvidenceExclusion(
    BaseModel
):
    """Explicit request to exclude one contradictory Evidence item."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    evidence_id: str = Field(
        pattern=_EVIDENCE_ID_PATTERN,
    )

    reason_code: EvidenceExclusionReason

    reason: str = Field(
        min_length=1,
    )

    supporting_evidence_ids: tuple[
        str,
        ...
    ] = Field(
        min_length=1,
    )

    @field_validator(
        "reason",
    )
    @classmethod
    def _reason_nonblank(
        cls,
        value: str,
    ) -> str:
        return _nonblank(
            value,
            field_name="reason",
        )

    @field_validator(
        "supporting_evidence_ids",
    )
    @classmethod
    def _supporting_ids_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        normalized = _unique_strings(
            value,
            field_name=(
                "supporting_evidence_ids"
            ),
        )

        import re

        for evidence_id in normalized:
            if (
                re.fullmatch(
                    _EVIDENCE_ID_PATTERN,
                    evidence_id,
                )
                is None
            ):
                raise ValueError(
                    "supporting_evidence_ids "
                    "must use EVID-000001 format"
                )

        return normalized

    @model_validator(
        mode="after",
    )
    def _cannot_support_self(
        self,
    ) -> CandidateEvidenceExclusion:
        if (
            self.evidence_id
            in self.supporting_evidence_ids
        ):
            raise ValueError(
                "excluded Evidence cannot "
                "support its own exclusion"
            )

        return self


class CandidateRequirementAuditResult(
    BaseModel
):
    """Task Auditor's non-authoritative final verdict for one Requirement."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    automated_verdict: AutomatedVerdict

    check_ids: tuple[
        str,
        ...
    ] = ()

    evidence_ids: tuple[
        str,
        ...
    ] = ()

    clause_coverage: dict[
        str,
        tuple[
            str,
            ...
        ],
    ] = Field(
        default_factory=dict,
    )

    precondition_usage: dict[
        str,
        tuple[
            str,
            ...
        ],
    ] = Field(
        default_factory=dict,
    )

    verification_constraints: dict[
        str,
        CandidateVerificationConstraintResult,
    ] = Field(
        default_factory=dict,
    )

    challenge_check_ids: tuple[
        str,
        ...
    ] = ()

    excluded_evidence: tuple[
        CandidateEvidenceExclusion,
        ...
    ] = ()

    material_uncertainties: tuple[
        str,
        ...
    ] = ()

    rationale: str = Field(
        min_length=1,
    )

    @field_validator(
        "check_ids",
        "challenge_check_ids",
    )
    @classmethod
    def _check_ids_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        import re

        normalized = _unique_strings(
            value,
            field_name="check_ids",
        )

        for check_id in normalized:
            if (
                re.fullmatch(
                    _CHECK_ID_PATTERN,
                    check_id,
                )
                is None
            ):
                raise ValueError(
                    "Check IDs must use "
                    "CHK-000001 format"
                )

        return normalized

    @field_validator(
        "evidence_ids",
    )
    @classmethod
    def _top_evidence_ids_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        import re

        normalized = _unique_strings(
            value,
            field_name="evidence_ids",
        )

        for evidence_id in normalized:
            if (
                re.fullmatch(
                    _EVIDENCE_ID_PATTERN,
                    evidence_id,
                )
                is None
            ):
                raise ValueError(
                    "Evidence IDs must use "
                    "EVID-000001 format"
                )

        return normalized

    @field_validator(
        "material_uncertainties",
    )
    @classmethod
    def _uncertainties_valid(
        cls,
        value: tuple[
            str,
            ...
        ],
    ) -> tuple[
        str,
        ...
    ]:
        return _unique_strings(
            value,
            field_name=(
                "material_uncertainties"
            ),
        )

    @field_validator(
        "rationale",
    )
    @classmethod
    def _rationale_nonblank(
        cls,
        value: str,
    ) -> str:
        return _nonblank(
            value,
            field_name="rationale",
        )

    @model_validator(
        mode="after",
    )
    def _nested_identity_uniqueness(
        self,
    ) -> CandidateRequirementAuditResult:
        excluded_ids = tuple(
            exclusion.evidence_id
            for exclusion in (
                self.excluded_evidence
            )
        )

        if (
            len(
                excluded_ids
            )
            != len(
                set(
                    excluded_ids
                )
            )
        ):
            raise ValueError(
                "excluded_evidence must not "
                "repeat evidence_id"
            )

        for mapping_name, mapping in (
            (
                "clause_coverage",
                self.clause_coverage,
            ),
            (
                "precondition_usage",
                self.precondition_usage,
            ),
        ):
            for key, values in mapping.items():
                _nonblank(
                    key,
                    field_name=(
                        f"{mapping_name} key"
                    ),
                )

                _unique_strings(
                    values,
                    field_name=(
                        f"{mapping_name}[{key}]"
                    ),
                )

        return self


class CandidateAuditResult(
    BaseModel
):
    """Strict model-authored whole-cycle verdict proposal."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    requirements: dict[
        str,
        CandidateRequirementAuditResult,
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
        if value != SCHEMA_VERSION:
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        return value

    @field_validator(
        "requirements",
    )
    @classmethod
    def _requirement_ids_valid(
        cls,
        value: dict[
            str,
            CandidateRequirementAuditResult,
        ],
    ) -> dict[
        str,
        CandidateRequirementAuditResult,
    ]:
        import re

        for requirement_id in value:
            if (
                re.fullmatch(
                    _REQUIREMENT_ID_PATTERN,
                    requirement_id,
                )
                is None
            ):
                raise ValueError(
                    "Requirement map keys "
                    "must use valid Requirement IDs"
                )

        return dict(
            sorted(
                value.items()
            )
        )


class AuditResultDocument(
    BaseModel
):
    """Controller-validated authoritative Audit Result value."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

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

    audit_input_fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )

    audit_plan_fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )

    requirements: dict[
        str,
        CandidateRequirementAuditResult,
    ]

    @field_validator(
        "schema_version",
    )
    @classmethod
    def _authoritative_schema_version(
        cls,
        value: int,
    ) -> int:
        if value != SCHEMA_VERSION:
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        return value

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


def candidate_audit_result_json_schema(
) -> dict[
    str,
    object,
]:
    """Return the strict structured-output schema for final Auditor verdicts."""
    return CandidateAuditResult.model_json_schema()


def parse_candidate_audit_result(
    payload: object,
) -> CandidateAuditResult:
    """Strictly parse one non-authoritative Task Auditor verdict proposal."""
    try:
        return (
            CandidateAuditResult
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise AuditResultSchemaError(
            str(
                exc
            )
        ) from exc


def _canonical_fingerprint(
    payload: object,
) -> str:
    return (
        "sha256:"
        + canonical_phase_b_payload_digest(
            payload
        )
    )


def _audit_input_fingerprint(
    context: PhaseBAuditContext,
) -> str:
    sources = [
        {
            "source_path": (
                source.source_path
            ),
            "source_role": (
                source.source_role
            ),
            "markdown": (
                source.markdown
            ),
        }
        for source in (
            context.frozen_requirements
        )
    ]

    payload = {
        "task_id": (
            context.task_id
        ),
        "audit_cycle": (
            context.audit_context
            .audit_cycle
        ),
        "requirement_revision_id": (
            context.audit_context
            .requirement_revision_id
        ),
        "project_snapshot_id": (
            context.audit_context
            .project_snapshot_id
        ),
        "frozen_requirement_sources": (
            sources
        ),
        "project_snapshot": (
            context.project_snapshot
            .model_dump(
                mode="json"
            )
        ),
    }

    return _canonical_fingerprint(
        payload
    )


def _audit_plan_fingerprint(
    context: PhaseBAuditContext,
) -> str:
    return _canonical_fingerprint(
        context.audit_plan.model_dump(
            mode="json"
        )
    )


def _authoritative_clause_sets(
    requirement: ParsedRequirement,
) -> tuple[
    frozenset[str],
    frozenset[str],
    frozenset[str],
]:
    """Return authoritative cover/PRE/VC reference sets.

    Phase A already owns the canonical structural clause extraction logic.
    Reuse that parser-derived mechanical mapping here rather than interpreting
    Requirement prose again.
    """
    (
        _all_refs,
        covers_refs,
        precondition_refs,
        constraint_refs,
    ) = _audit_plan_allowed_clause_sets(
        requirement
    )

    return (
        frozenset(
            covers_refs
        ),
        frozenset(
            precondition_refs
        ),
        frozenset(
            constraint_refs
        ),
    )


def _within_automatic_audit_authority(
    item: EvidenceDocument,
) -> bool:
    """Whether one Evidence item is the automatic Audit Result's to resolve.

    The ``unresolved_contradictory_evidence`` invariant holds a verified
    verdict responsible only for contradictory Evidence that existed inside
    the automatic audit authority window: Evidence produced by the automated
    audit itself (Development Agent, external verifier, or Task Auditor).

    Human Verification Evidence (``producer == "human"``) is created only by
    the Human Verification application seam, which runs strictly after the
    HVRQ was issued — that is, after the automatic Audit Result for the same
    Audit Cycle was already finalized. A finalized Audit Result can never
    have excluded or resolved it, so requiring that would misclassify an
    expected post-audit authority transition as an Auditor protocol failure.

    Rejected Human Evidence belongs to the Human Verification -> Requirement
    State -> Repair seam instead: Requirement State records the rejection as
    blocking, the Verified Gate turns that into ``repair_required``, and the
    existing Repair authority (bounded by the durable repair budget) handles
    it. Every other producer remains inside the fail-closed invariant.
    """
    return (
        item.producer
        != "human"
    )


def validate_candidate_audit_result(
    *,
    context: PhaseBAuditContext,
    requirements: Mapping[
        str,
        ParsedRequirement,
    ],
    candidate: CandidateAuditResult,
) -> AuditResultDocument:
    """Mechanically validate final Task Auditor Requirement verdicts.

    Passing this validator means the candidate satisfies the Controller-owned
    structural and Verified Gate prerequisites represented here.

    It does not mean the Controller authored the semantic verdict.
    """
    issues: list[
        AuditResultValidationIssue
    ] = []

    authoritative_requirement_ids = set(
        requirements
    )

    candidate_requirement_ids = set(
        candidate.requirements
    )

    if (
        candidate_requirement_ids
        != authoritative_requirement_ids
    ):
        missing = sorted(
            authoritative_requirement_ids
            - candidate_requirement_ids
        )

        extra = sorted(
            candidate_requirement_ids
            - authoritative_requirement_ids
        )

        if missing:
            issues.append(
                AuditResultValidationIssue(
                    type=(
                        "missing_requirements"
                    ),
                    detail=",".join(
                        missing
                    ),
                )
            )

        if extra:
            issues.append(
                AuditResultValidationIssue(
                    type=(
                        "unknown_requirements"
                    ),
                    detail=",".join(
                        extra
                    ),
                )
            )

    all_check_ids = set(
        context.all_check_ids
    )

    finalized_check_ids = set(
        context.finalized_check_ids
    )

    if (
        all_check_ids
        != finalized_check_ids
    ):
        missing_results = sorted(
            all_check_ids
            - finalized_check_ids
        )

        issues.append(
            AuditResultValidationIssue(
                type=(
                    "unfinalized_checks"
                ),
                detail=",".join(
                    missing_results
                ),
            )
        )

    check_results = {
        result.check_id: result
        for result in (
            context.check_results
        )
    }

    evidence = {
        item.evidence_id: item
        for item in (
            context.evidence
        )
    }

    expected_revision = (
        context.audit_context
        .requirement_revision_id
    )

    expected_snapshot = (
        context.audit_context
        .project_snapshot_id
    )

    expected_cycle = (
        context.audit_context
        .audit_cycle
    )

    for (
        requirement_id,
        requirement,
    ) in requirements.items():
        proposed = (
            candidate.requirements.get(
                requirement_id
            )
        )

        if proposed is None:
            continue

        verification = (
            requirement.verification
        )

        if verification == "manual":
            if (
                proposed.automated_verdict
                != "not_required"
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "manual_verdict_must_be_not_required"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                    )
                )

            if any(
                (
                    proposed.check_ids,
                    proposed.evidence_ids,
                    proposed.clause_coverage,
                    proposed.precondition_usage,
                    proposed.verification_constraints,
                    proposed.challenge_check_ids,
                    proposed.excluded_evidence,
                    proposed.material_uncertainties,
                )
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "manual_verdict_has_automated_artifacts"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                    )
                )

            continue

        if (
            proposed.automated_verdict
            == "not_required"
        ):
            issues.append(
                AuditResultValidationIssue(
                    type=(
                        "automated_verdict_cannot_be_not_required"
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                )
            )

        (
            cover_refs,
            precondition_refs,
            constraint_refs,
        ) = _authoritative_clause_sets(
            requirement
        )

        candidate_check_set = set(
            proposed.check_ids
        )

        candidate_evidence_set = set(
            proposed.evidence_ids
        )

        for check_id in (
            proposed.check_ids
        ):
            result = (
                check_results.get(
                    check_id
                )
            )

            if result is None:
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "invalid_check_reference"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=check_id,
                    )
                )
                continue

            if (
                result.requirement_id
                != requirement_id
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "check_requirement_mismatch"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=check_id,
                    )
                )

        for evidence_id in (
            proposed.evidence_ids
        ):
            item = evidence.get(
                evidence_id
            )

            if item is None:
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "invalid_evidence_reference"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=evidence_id,
                    )
                )
                continue

            if (
                item.requirement_id
                != requirement_id
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "evidence_requirement_mismatch"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=evidence_id,
                    )
                )

            if (
                item.requirement_revision_id
                != expected_revision
                or item.project_snapshot_id
                != expected_snapshot
                or item.audit_cycle
                != expected_cycle
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "stale_evidence_reference"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=evidence_id,
                    )
                )

        coverage_keys = set(
            proposed.clause_coverage
        )

        unknown_coverage = sorted(
            coverage_keys
            - cover_refs
        )

        for clause_ref in (
            unknown_coverage
        ):
            issues.append(
                AuditResultValidationIssue(
                    type=(
                        "unknown_clause_coverage"
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    artifact_id=clause_ref,
                )
            )

        for (
            clause_ref,
            evidence_ids,
        ) in (
            proposed
            .clause_coverage
            .items()
        ):
            if not evidence_ids:
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "empty_clause_coverage"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=clause_ref,
                    )
                )

            for evidence_id in (
                evidence_ids
            ):
                if (
                    evidence_id
                    not in candidate_evidence_set
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "coverage_evidence_not_declared"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=(
                                evidence_id
                            ),
                            detail=clause_ref,
                        )
                    )

        usage_keys = set(
            proposed.precondition_usage
        )

        for precondition_ref in sorted(
            usage_keys
            - precondition_refs
        ):
            issues.append(
                AuditResultValidationIssue(
                    type=(
                        "unknown_precondition_usage"
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    artifact_id=(
                        precondition_ref
                    ),
                )
            )

        for (
            precondition_ref,
            check_ids,
        ) in (
            proposed
            .precondition_usage
            .items()
        ):
            if not check_ids:
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "empty_precondition_usage"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            precondition_ref
                        ),
                    )
                )

            for check_id in check_ids:
                if (
                    check_id
                    not in candidate_check_set
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "precondition_check_not_declared"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=check_id,
                            detail=(
                                precondition_ref
                            ),
                        )
                    )

                    continue

                result = (
                    check_results.get(
                        check_id
                    )
                )

                if result is None:
                    continue

                if (
                    precondition_ref
                    not in (
                        result
                        .check_spec
                        .applies_preconditions
                    )
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "precondition_check_binding_mismatch"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=check_id,
                            detail=(
                                precondition_ref
                            ),
                        )
                    )

        for check_id in (
            proposed.check_ids
        ):
            result = (
                check_results.get(
                    check_id
                )
            )

            if result is None:
                continue

            for precondition_ref in (
                result
                .check_spec
                .applies_preconditions
            ):
                if (
                    check_id
                    not in (
                        proposed
                        .precondition_usage
                        .get(
                            precondition_ref,
                            (),
                        )
                    )
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "missing_precondition_trace"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=check_id,
                            detail=(
                                precondition_ref
                            ),
                        )
                    )

        constraint_keys = set(
            proposed.verification_constraints
        )

        for constraint_ref in sorted(
            constraint_keys
            - constraint_refs
        ):
            issues.append(
                AuditResultValidationIssue(
                    type=(
                        "unknown_verification_constraint"
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    artifact_id=(
                        constraint_ref
                    ),
                )
            )

        for (
            constraint_ref,
            constraint_result,
        ) in (
            proposed
            .verification_constraints
            .items()
        ):
            for evidence_id in (
                constraint_result
                .evidence_ids
            ):
                if (
                    evidence_id
                    not in candidate_evidence_set
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "constraint_evidence_not_declared"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=(
                                evidence_id
                            ),
                            detail=(
                                constraint_ref
                            ),
                        )
                    )

        for challenge_id in (
            proposed.challenge_check_ids
        ):
            if (
                challenge_id
                not in candidate_check_set
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "challenge_check_not_declared"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            challenge_id
                        ),
                    )
                )

                continue

            result = (
                check_results.get(
                    challenge_id
                )
            )

            if result is None:
                continue

            if (
                result.requirement_id
                != requirement_id
                or result.check_spec.role
                != "challenge"
                or result.disposition
                != "executed"
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "invalid_challenge_check"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            challenge_id
                        ),
                    )
                )

        valid_excluded: set[
            str
        ] = set()

        for exclusion in (
            proposed.excluded_evidence
        ):
            excluded = evidence.get(
                exclusion.evidence_id
            )

            if (
                exclusion.evidence_id
                not in candidate_evidence_set
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "excluded_evidence_not_declared"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            exclusion.evidence_id
                        ),
                    )
                )

            if (
                excluded is None
                or excluded.requirement_id
                != requirement_id
                or excluded.requirement_revision_id
                != expected_revision
                or excluded.project_snapshot_id
                != expected_snapshot
                or excluded.audit_cycle
                != expected_cycle
                or excluded.result
                != "contradicts"
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "invalid_evidence_exclusion"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            exclusion.evidence_id
                        ),
                    )
                )

                continue

            supporting_valid = True

            for support_id in (
                exclusion
                .supporting_evidence_ids
            ):
                support = evidence.get(
                    support_id
                )

                if (
                    support_id
                    not in candidate_evidence_set
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "exclusion_support_not_declared"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=(
                                support_id
                            ),
                            detail=(
                                exclusion.evidence_id
                            ),
                        )
                    )

                    supporting_valid = False

                if (
                    support is None
                    or support.requirement_id
                    != requirement_id
                    or support.requirement_revision_id
                    != expected_revision
                    or support.project_snapshot_id
                    != expected_snapshot
                    or support.audit_cycle
                    != expected_cycle
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "invalid_exclusion_support"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=(
                                support_id
                            ),
                            detail=(
                                exclusion.evidence_id
                            ),
                        )
                    )

                    supporting_valid = False

            if supporting_valid:
                valid_excluded.add(
                    exclusion.evidence_id
                )

        # Authority window of the unresolved-contradiction invariant: only
        # Evidence produced inside the automatic audit. Post-audit Human
        # Verification Evidence is excluded here and judged by Requirement
        # State / the Verified Gate instead (see
        # ``_within_automatic_audit_authority``).
        current_requirement_evidence = tuple(
            item
            for item in evidence.values()
            if (
                item.requirement_id
                == requirement_id
                and item.requirement_revision_id
                == expected_revision
                and item.project_snapshot_id
                == expected_snapshot
                and item.audit_cycle
                == expected_cycle
                and _within_automatic_audit_authority(
                    item
                )
            )
        )

        unresolved_contradictions = tuple(
            item
            for item in (
                current_requirement_evidence
            )
            if (
                item.result
                == "contradicts"
                and item.evidence_id
                not in valid_excluded
            )
        )

        if (
            proposed.automated_verdict
            == "verified"
        ):
            missing_coverage = sorted(
                cover_refs
                - coverage_keys
            )

            for clause_ref in (
                missing_coverage
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "missing_clause_coverage"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=clause_ref,
                    )
                )

            for (
                clause_ref,
                evidence_ids,
            ) in (
                proposed
                .clause_coverage
                .items()
            ):
                for evidence_id in (
                    evidence_ids
                ):
                    item = evidence.get(
                        evidence_id
                    )

                    if (
                        item is not None
                        and item.result
                        != "supports"
                    ):
                        issues.append(
                            AuditResultValidationIssue(
                                type=(
                                    "non_supporting_clause_evidence"
                                ),
                                requirement_id=(
                                    requirement_id
                                ),
                                artifact_id=(
                                    evidence_id
                                ),
                                detail=(
                                    clause_ref
                                ),
                            )
                        )

            missing_constraints = sorted(
                constraint_refs
                - constraint_keys
            )

            for constraint_ref in (
                missing_constraints
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "missing_verification_constraint"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            constraint_ref
                        ),
                    )
                )

            for (
                constraint_ref,
                constraint_result,
            ) in (
                proposed
                .verification_constraints
                .items()
            ):
                if (
                    constraint_ref
                    in constraint_refs
                    and not (
                        constraint_result
                        .satisfied
                    )
                ):
                    issues.append(
                        AuditResultValidationIssue(
                            type=(
                                "unsatisfied_verification_constraint"
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            artifact_id=(
                                constraint_ref
                            ),
                        )
                    )

                for evidence_id in (
                    constraint_result
                    .evidence_ids
                ):
                    item = evidence.get(
                        evidence_id
                    )

                    if (
                        item is not None
                        and item.result
                        != "supports"
                    ):
                        issues.append(
                            AuditResultValidationIssue(
                                type=(
                                    "non_supporting_constraint_evidence"
                                ),
                                requirement_id=(
                                    requirement_id
                                ),
                                artifact_id=(
                                    evidence_id
                                ),
                                detail=(
                                    constraint_ref
                                ),
                            )
                        )

            valid_challenges = tuple(
                check_results[
                    challenge_id
                ]
                for challenge_id in (
                    proposed
                    .challenge_check_ids
                )
                if (
                    challenge_id
                    in check_results
                    and check_results[
                        challenge_id
                    ].requirement_id
                    == requirement_id
                    and check_results[
                        challenge_id
                    ].check_spec.role
                    == "challenge"
                    and check_results[
                        challenge_id
                    ].disposition
                    == "executed"
                )
            )

            if not valid_challenges:
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "missing_executed_challenge"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                    )
                )

            used_verification_evidence: set[
                str
            ] = set()

            for evidence_ids in (
                proposed
                .clause_coverage
                .values()
            ):
                used_verification_evidence.update(
                    evidence_ids
                )

            for constraint_result in (
                proposed
                .verification_constraints
                .values()
            ):
                used_verification_evidence.update(
                    constraint_result
                    .evidence_ids
                )

            if not any(
                (
                    evidence_id
                    in evidence
                    and evidence[
                        evidence_id
                    ].producer
                    == "task_auditor"
                )
                for evidence_id in (
                    used_verification_evidence
                )
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "missing_task_auditor_evidence"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                    )
                )

            for item in (
                unresolved_contradictions
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "unresolved_contradictory_evidence"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        artifact_id=(
                            item.evidence_id
                        ),
                    )
                )

            if (
                proposed
                .material_uncertainties
            ):
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "material_uncertainty_blocks_verified"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                    )
                )

        elif (
            proposed.automated_verdict
            == "confirmed_gap"
        ):
            declared_gap_evidence = tuple(
                evidence[
                    evidence_id
                ]
                for evidence_id in (
                    proposed.evidence_ids
                )
                if (
                    evidence_id
                    in evidence
                    and evidence[
                        evidence_id
                    ].requirement_id
                    == requirement_id
                    and evidence[
                        evidence_id
                    ].result
                    == "contradicts"
                    and evidence_id
                    not in valid_excluded
                )
            )

            if not declared_gap_evidence:
                issues.append(
                    AuditResultValidationIssue(
                        type=(
                            "confirmed_gap_requires_contradiction"
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                    )
                )

    if issues:
        raise AuditResultValidationError(
            tuple(
                issues
            )
        )

    try:
        return AuditResultDocument(
            schema_version=(
                SCHEMA_VERSION
            ),
            task_id=(
                context.task_id
            ),
            audit_cycle=(
                context.audit_context
                .audit_cycle
            ),
            requirement_revision_id=(
                context.audit_context
                .requirement_revision_id
            ),
            project_snapshot_id=(
                context.audit_context
                .project_snapshot_id
            ),
            audit_input_fingerprint=(
                _audit_input_fingerprint(
                    context
                )
            ),
            audit_plan_fingerprint=(
                _audit_plan_fingerprint(
                    context
                )
            ),
            requirements=(
                candidate.requirements
            ),
        )
    except ValidationError as exc:
        raise AuditResultSchemaError(
            str(
                exc
            )
        ) from exc
