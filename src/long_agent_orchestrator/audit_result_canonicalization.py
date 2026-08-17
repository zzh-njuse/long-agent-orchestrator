"""Deterministic Final Audit Result canonicalization (Controller compiler).

The Final Audit Result now has two representations:

    semantic verdict proposal  (Auditor-owned judgment, small structured
                                source language emitted as StructuredOutput)
        ->
    canonical CandidateAuditResult
                              (Controller-compiled strict protocol, the
                                persisted audit-result.json shape)

Ownership principle:

    MODEL JUDGES.
    CONTROLLER ACCOUNTS.
    VALIDATOR CHECKS.

The Auditor selects authoritative identities and makes semantic judgments.
It never retypes Controller-known mechanical relationships. The Controller
derives every mechanical field (declarations, Check identity, clause keys,
precondition traces, deterministic ordering) from durable artifacts and
fails closed on any selection that is inconsistent with those artifacts.

This module does not weaken or replace ``validate_candidate_audit_result``.
The compiled candidate still passes through that strict validator before
persistence, so the validator remains able to catch Canonicalizer defects.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from long_agent_orchestrator.audit_result import (
    _EVIDENCE_ID_PATTERN,
    _REQUIREMENT_ID_PATTERN,
    AuditResultSchemaError,
    AuditResultValidationError,
    AuditResultValidationIssue,
    AutomatedVerdict,
    CandidateAuditResult,
    CandidateEvidenceExclusion,
    CandidateRequirementAuditResult,
    CandidateVerificationConstraintResult,
    _authoritative_clause_sets,
    _nonblank,
    _unique_strings,
)
from long_agent_orchestrator.check_result import (
    CheckResultDocument,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceDocument,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)

SEMANTIC_SCHEMA_VERSION = 1

# Coarse structural grammar only. These patterns are defense-in-depth for
# StructuredOutput; the authoritative closed sets are always validated
# against the current ParsedRequirement by the Canonicalizer itself.
_COVER_CLAUSE_ID_PATTERN = (
    r"^(REQ|ACC-[0-9]+|FAIL-[0-9]+)$"
)

_VERIFICATION_CONSTRAINT_KEY_PATTERN = (
    r"^VC-[0-9]+$"
)


class SemanticVerdictProposalSchemaError(
    AuditResultSchemaError
):
    """Semantic verdict proposal violates its strict schema."""


class AuditResultCanonicalizationError(
    AuditResultValidationError
):
    """Semantic verdict proposal is inconsistent with authoritative artifacts.

    The Canonicalizer never guesses intent, never selects nearest-identity
    substitutes, and never changes the model verdict. Every rejection is a
    typed actionable issue intended for the existing bounded
    protocol-correction mechanism.
    """


class SemanticClauseSupport(
    BaseModel
):
    """Model judgment that specific Evidence positively supports one clause.

    ``clause_id`` must be SELECTED from the Controller-provided authoritative
    cover clause IDs (REQ / ACC-* / FAIL-*). Descriptive names are never
    substitute identifiers; explanation belongs in the Requirement rationale.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    clause_id: str = Field(
        pattern=(
            _COVER_CLAUSE_ID_PATTERN
        ),
    )

    evidence_ids: tuple[
        str,
        ...
    ] = Field(
        min_length=1,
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
        import re

        normalized = (
            _unique_strings(
                value,
                field_name=(
                    "clause_support evidence_ids"
                ),
            )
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
                    "clause_support evidence_ids "
                    "must use EVID-000001 format"
                )

        return normalized


class SemanticRequirementVerdict(
    BaseModel
):
    """Auditor-owned semantic verdict proposal for one Requirement.

    Deliberately contains only judgment fields. The Auditor never authors:

    - final ``evidence_ids`` declaration supersets;
    - ``check_ids`` / ``challenge_check_ids`` identity;
    - ``precondition_usage`` traces;
    - ``clause_coverage`` protocol keys;
    - audit identity or fingerprints.

    Those are compiled deterministically by the Controller from the
    authoritative audit context and this proposal.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    automated_verdict: (
        AutomatedVerdict
    )

    verdict_evidence_ids: tuple[
        str,
        ...
    ] = ()

    clause_support: tuple[
        SemanticClauseSupport,
        ...
    ] = ()

    verification_constraints: dict[
        str,
        CandidateVerificationConstraintResult,
    ] = Field(
        default_factory=dict,
    )

    evidence_exclusions: tuple[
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
        "verdict_evidence_ids",
    )
    @classmethod
    def _verdict_evidence_ids_valid(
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

        normalized = (
            _unique_strings(
                value,
                field_name=(
                    "verdict_evidence_ids"
                ),
            )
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
                    "verdict_evidence_ids "
                    "must use EVID-000001 format"
                )

        return normalized

    @field_validator(
        "verification_constraints",
    )
    @classmethod
    def _constraint_keys_valid(
        cls,
        value: dict[
            str,
            CandidateVerificationConstraintResult,
        ],
    ) -> dict[
        str,
        CandidateVerificationConstraintResult,
    ]:
        import re

        for constraint_ref in value:
            if (
                re.fullmatch(
                    _VERIFICATION_CONSTRAINT_KEY_PATTERN,
                    constraint_ref,
                )
                is None
            ):
                raise ValueError(
                    "verification_constraints keys "
                    "must use VC-1 format"
                )

        return dict(
            sorted(
                value.items()
            )
        )

    @field_validator(
        "evidence_exclusions",
    )
    @classmethod
    def _exclusions_unique(
        cls,
        value: tuple[
            CandidateEvidenceExclusion,
            ...
        ],
    ) -> tuple[
        CandidateEvidenceExclusion,
        ...
    ]:
        excluded_ids = tuple(
            exclusion.evidence_id
            for exclusion in value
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
                "evidence_exclusions must not "
                "repeat evidence_id"
            )

        return value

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


class SemanticVerdictProposal(
    BaseModel
):
    """Strict model-authored semantic source document for one Audit Cycle."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SEMANTIC_SCHEMA_VERSION
    )

    requirements: dict[
        str,
        SemanticRequirementVerdict,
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
        if (
            value
            != SEMANTIC_SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SEMANTIC_SCHEMA_VERSION}"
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
            SemanticRequirementVerdict,
        ],
    ) -> dict[
        str,
        SemanticRequirementVerdict,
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


def semantic_verdict_proposal_json_schema(
) -> dict[
    str,
    object,
]:
    """Return the structured-output schema for the semantic proposal.

    ``schema_version`` is a Controller-known constant, so the
    provider-facing schema omits it: the Auditor never echoes it, and
    the strict Pydantic default refills the value locally after
    parsing.  Fails loudly if the emitted Pydantic layout ever changes
    so the echo removal would silently stop applying.
    """

    schema = (
        SemanticVerdictProposal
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
            "unexpected "
            "SemanticVerdictProposal "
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
            "unexpected "
            "SemanticVerdictProposal "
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
            "unexpected "
            "SemanticVerdictProposal "
            "provider schema shape: "
            "schema_version is expected "
            "to exist before being "
            "stripped"
        )

    del properties[
        "schema_version"
    ]

    return schema


def parse_semantic_verdict_proposal(
    payload: object,
) -> SemanticVerdictProposal:
    """Strictly parse one Auditor semantic verdict proposal."""
    try:
        return (
            SemanticVerdictProposal
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            SemanticVerdictProposalSchemaError(
                str(
                    exc
                )
            )
        ) from exc


class _CanonicalizationState:
    """Per-proposal accumulator for typed issues and validated selections."""

    def __init__(
        self,
        *,
        evidence: Mapping[
            str,
            EvidenceDocument,
        ],
        expected_revision: str,
        expected_snapshot: str,
        expected_cycle: int,
    ) -> None:
        self.evidence = evidence

        self.expected_revision = (
            expected_revision
        )

        self.expected_snapshot = (
            expected_snapshot
        )

        self.expected_cycle = (
            expected_cycle
        )

        self.issues: list[
            AuditResultValidationIssue
        ] = []

        # (Requirement, Evidence) selections already mechanically validated
        # while compiling this proposal, so one invalid selection referenced
        # from several semantic roles reports exactly once. Validation is
        # scoped per Requirement: the same Evidence validated under its
        # owning Requirement must still fail closed when a different
        # Requirement references it.
        self._validated: set[
            tuple[
                str,
                str,
            ]
        ] = set()

    def issue(
        self,
        *,
        type: str,
        requirement_id: (
            str
            | None
        ) = None,
        artifact_id: (
            str
            | None
        ) = None,
        detail: str | None = None,
    ) -> None:
        self.issues.append(
            AuditResultValidationIssue(
                type=type,
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    artifact_id
                ),
                detail=detail,
            )
        )

    def validate_evidence(
        self,
        evidence_id: str,
        *,
        requirement_id: str,
    ) -> bool:
        """Fail closed on one Evidence selection against authoritative state.

        Returns whether the identity is current, existing, and owned by the
        Requirement. Never repairs or substitutes an invalid selection.
        """

        selection = (
            requirement_id,
            evidence_id,
        )

        if (
            selection
            in self._validated
        ):
            return True

        item = (
            self
            .evidence
            .get(
                evidence_id
            )
        )

        if item is None:
            self.issue(
                type=(
                    "unknown_evidence_reference"
                ),
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    evidence_id
                ),
            )

            return False

        if (
            item.requirement_id
            != requirement_id
        ):
            self.issue(
                type=(
                    "evidence_requirement_mismatch"
                ),
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    evidence_id
                ),
            )

            return False

        if (
            item.requirement_revision_id
            != self.expected_revision
            or item.project_snapshot_id
            != self.expected_snapshot
            or item.audit_cycle
            != self.expected_cycle
        ):
            self.issue(
                type=(
                    "stale_evidence_reference"
                ),
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    evidence_id
                ),
            )

            return False

        self._validated.add(
            selection
        )

        return True

    def positive_support(
        self,
        evidence_id: str,
        *,
        requirement_id: str,
        issue_type: str,
        detail: str | None = None,
    ) -> None:
        """Reject non-``supports`` Evidence used as positive support."""

        item = (
            self
            .evidence
            .get(
                evidence_id
            )
        )

        if (
            item is not None
            and item.result
            != "supports"
        ):
            self.issue(
                type=issue_type,
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    evidence_id
                ),
                detail=detail,
            )


def _requirement_check_results(
    context: PhaseBAuditContext,
    *,
    requirement_id: str,
) -> dict[
    str,
    CheckResultDocument,
]:
    """Return authoritative Check Results owned by one Requirement."""

    return {
        result.check_id: result
        for result in (
            context
            .check_results
        )
        if (
            result.requirement_id
            == requirement_id
        )
    }


def _executed_challenge_check_ids(
    checks: Mapping[
        str,
        CheckResultDocument,
    ],
) -> frozenset[
    str
]:
    """Return the Requirement's executed challenge Checks.

    The challenge obligation is Controller-known from authoritative Check
    Results, not an Auditor memory task.
    """

    return frozenset(
        check_id
        for check_id, result in (
            checks.items()
        )
        if (
            result.check_spec.role
            == "challenge"
            and result.disposition
            == "executed"
        )
    )


def _canonicalize_manual_requirement(
    *,
    requirement_id: str,
    proposed: SemanticRequirementVerdict,
    state: _CanonicalizationState,
) -> CandidateRequirementAuditResult:
    """Compile one manual Requirement proposal, or fail closed."""

    if (
        proposed.automated_verdict
        != "not_required"
    ):
        state.issue(
            type=(
                "manual_verdict_must_be_not_required"
            ),
            requirement_id=(
                requirement_id
            ),
        )

    if any(
        (
            proposed
            .verdict_evidence_ids,
            proposed
            .clause_support,
            proposed
            .verification_constraints,
            proposed
            .evidence_exclusions,
            proposed
            .material_uncertainties,
        )
    ):
        state.issue(
            type=(
                "manual_verdict_has_automated_artifacts"
            ),
            requirement_id=(
                requirement_id
            ),
        )

    return (
        CandidateRequirementAuditResult(
            automated_verdict=(
                "not_required"
            ),
            rationale=(
                proposed.rationale
            ),
        )
    )


def _canonicalize_automated_requirement(
    *,
    requirement_id: str,
    requirement: ParsedRequirement,
    proposed: SemanticRequirementVerdict,
    checks: Mapping[
        str,
        CheckResultDocument,
    ],
    state: _CanonicalizationState,
) -> CandidateRequirementAuditResult:
    """Compile one auto/hybrid Requirement proposal, or fail closed."""

    if (
        proposed.automated_verdict
        == "not_required"
    ):
        state.issue(
            type=(
                "automated_verdict_cannot_be_not_required"
            ),
            requirement_id=(
                requirement_id
            ),
        )

    (
        cover_refs,
        _precondition_refs,
        constraint_refs,
    ) = _authoritative_clause_sets(
        requirement
    )

    # --- semantic selection validation against closed identity sets ---

    for evidence_id in (
        proposed
        .verdict_evidence_ids
    ):
        state.validate_evidence(
            evidence_id,
            requirement_id=(
                requirement_id
            ),
        )

    support_by_clause: dict[
        str,
        tuple[
            str,
            ...
        ],
    ] = {}

    for support in (
        proposed
        .clause_support
    ):
        if (
            support.clause_id
            not in cover_refs
        ):
            state.issue(
                type=(
                    "unknown_clause_support"
                ),
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    support.clause_id
                ),
            )

            continue

        if (
            support.clause_id
            in support_by_clause
        ):
            state.issue(
                type=(
                    "duplicate_clause_support"
                ),
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    support.clause_id
                ),
            )

            continue

        references_valid = True

        for evidence_id in (
            support.evidence_ids
        ):
            if not (
                state.validate_evidence(
                    evidence_id,
                    requirement_id=(
                        requirement_id
                    ),
                )
            ):
                references_valid = False

        if not references_valid:
            continue

        for evidence_id in (
            support.evidence_ids
        ):
            state.positive_support(
                evidence_id,
                requirement_id=(
                    requirement_id
                ),
                issue_type=(
                    "non_supporting_clause_evidence"
                ),
                detail=(
                    support.clause_id
                ),
            )

        support_by_clause[
            support.clause_id
        ] = tuple(
            sorted(
                set(
                    support
                    .evidence_ids
                )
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
            not in constraint_refs
        ):
            state.issue(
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

        for evidence_id in (
            constraint_result
            .evidence_ids
        ):
            state.validate_evidence(
                evidence_id,
                requirement_id=(
                    requirement_id
                ),
            )

            if (
                constraint_result
                .satisfied
            ):
                state.positive_support(
                    evidence_id,
                    requirement_id=(
                        requirement_id
                    ),
                    issue_type=(
                        "non_supporting_constraint_evidence"
                    ),
                    detail=(
                        constraint_ref
                    ),
                )

    excluded_targets: set[
        str
    ] = set()

    for exclusion in (
        proposed
        .evidence_exclusions
    ):
        target = (
            state
            .evidence
            .get(
                exclusion.evidence_id
            )
        )

        target_valid = (
            state.validate_evidence(
                exclusion.evidence_id,
                requirement_id=(
                    requirement_id
                ),
            )
        )

        for support_id in (
            exclusion
            .supporting_evidence_ids
        ):
            state.validate_evidence(
                support_id,
                requirement_id=(
                    requirement_id
                ),
            )

        if not target_valid:
            continue

        assert target is not None

        if (
            target.result
            != "contradicts"
        ):
            state.issue(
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

            continue

        excluded_targets.add(
            exclusion.evidence_id
        )

    if (
        proposed.automated_verdict
        == "verified"
    ):
        for clause_ref in sorted(
            cover_refs
            - set(
                support_by_clause
            )
        ):
            state.issue(
                type=(
                    "missing_clause_coverage"
                ),
                requirement_id=(
                    requirement_id
                ),
                artifact_id=(
                    clause_ref
                ),
            )

        for constraint_ref in sorted(
            constraint_refs
            - set(
                proposed
                .verification_constraints
            )
        ):
            state.issue(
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
                state.issue(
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

    # --- deterministic Controller-owned mechanical compilation ---

    declared_evidence: set[
        str
    ] = set(
        proposed
        .verdict_evidence_ids
    )

    for evidence_ids in (
        support_by_clause
        .values()
    ):
        declared_evidence.update(
            evidence_ids
        )

    for (
        constraint_result
    ) in (
        proposed
        .verification_constraints
        .values()
    ):
        declared_evidence.update(
            constraint_result
            .evidence_ids
        )

    for exclusion in (
        proposed
        .evidence_exclusions
    ):
        declared_evidence.add(
            exclusion.evidence_id
        )

        declared_evidence.update(
            exclusion
            .supporting_evidence_ids
        )

    challenge_ids = (
        _executed_challenge_check_ids(
            checks
        )
    )

    considered_check_ids = (
        challenge_ids
        | {
            check_id
            for check_id, result in (
                checks.items()
            )
            if (
                set(
                    result.evidence_ids
                )
                & declared_evidence
            )
        }
    )

    precondition_usage: dict[
        str,
        list[
            str,
        ],
    ] = {}

    for check_id in sorted(
        considered_check_ids
    ):
        for precondition_ref in (
            checks[
                check_id
            ]
            .check_spec
            .applies_preconditions
        ):
            bound = (
                precondition_usage
                .setdefault(
                    precondition_ref,
                    [],
                )
            )

            if (
                check_id
                not in bound
            ):
                bound.append(
                    check_id
                )

    return (
        CandidateRequirementAuditResult(
            automated_verdict=(
                proposed
                .automated_verdict
            ),
            check_ids=tuple(
                sorted(
                    considered_check_ids
                )
            ),
            evidence_ids=tuple(
                sorted(
                    declared_evidence
                )
            ),
            clause_coverage={
                clause_id: (
                    support_by_clause[
                        clause_id
                    ]
                )
                for clause_id in sorted(
                    support_by_clause
                )
            },
            precondition_usage={
                precondition_ref: (
                    tuple(
                        sorted(
                            check_ids
                        )
                    )
                )
                for (
                    precondition_ref,
                    check_ids,
                ) in (
                    precondition_usage
                    .items()
                )
            },
            verification_constraints={
                constraint_ref: (
                    proposed
                    .verification_constraints[
                        constraint_ref
                    ]
                )
                for constraint_ref in sorted(
                    proposed
                    .verification_constraints
                )
            },
            challenge_check_ids=tuple(
                sorted(
                    challenge_ids
                )
            ),
            excluded_evidence=tuple(
                sorted(
                    proposed
                    .evidence_exclusions,
                    key=(
                        lambda exclusion: (
                            exclusion
                            .evidence_id
                        )
                    ),
                )
            ),
            material_uncertainties=tuple(
                sorted(
                    set(
                        proposed
                        .material_uncertainties
                    )
                )
            ),
            rationale=(
                proposed.rationale
            ),
        )
    )


def canonicalize_final_verdict(
    *,
    context: PhaseBAuditContext,
    requirements: Mapping[
        str,
        ParsedRequirement,
    ],
    proposal: SemanticVerdictProposal,
) -> CandidateAuditResult:
    """Compile one semantic verdict proposal into the canonical protocol.

    Fails closed with typed actionable issues whenever a semantic selection
    is inconsistent with authoritative artifacts. Never guesses an intended
    identity, never silently drops a model choice, and never changes the
    proposed verdict.
    """

    state = (
        _CanonicalizationState(
            evidence={
                item.evidence_id: item
                for item in (
                    context.evidence
                )
            },
            expected_revision=(
                context
                .audit_context
                .requirement_revision_id
            ),
            expected_snapshot=(
                context
                .audit_context
                .project_snapshot_id
            ),
            expected_cycle=(
                context
                .audit_context
                .audit_cycle
            ),
        )
    )

    authoritative_ids = set(
        requirements
    )

    proposed_ids = set(
        proposal.requirements
    )

    for requirement_id in sorted(
        authoritative_ids
        - proposed_ids
    ):
        state.issue(
            type=(
                "missing_requirements"
            ),
            detail=requirement_id,
        )

    for requirement_id in sorted(
        proposed_ids
        - authoritative_ids
    ):
        state.issue(
            type=(
                "unknown_requirements"
            ),
            detail=requirement_id,
        )

    canonical: dict[
        str,
        CandidateRequirementAuditResult,
    ] = {}

    for requirement_id in sorted(
        requirements
    ):
        proposed = (
            proposal
            .requirements
            .get(
                requirement_id
            )
        )

        if proposed is None:
            continue

        requirement = (
            requirements[
                requirement_id
            ]
        )

        if (
            requirement.verification
            == "manual"
        ):
            canonical[
                requirement_id
            ] = (
                _canonicalize_manual_requirement(
                    requirement_id=(
                        requirement_id
                    ),
                    proposed=(
                        proposed
                    ),
                    state=state,
                )
            )

            continue

        canonical[
            requirement_id
        ] = (
            _canonicalize_automated_requirement(
                requirement_id=(
                    requirement_id
                ),
                requirement=(
                    requirement
                ),
                proposed=(
                    proposed
                ),
                checks=(
                    _requirement_check_results(
                        context,
                        requirement_id=(
                            requirement_id
                        ),
                    )
                ),
                state=state,
            )
        )

    if state.issues:
        # One invalid identity can be semantically referenced from several
        # roles; collapse exact duplicates so each rejection stays actionable.
        unique_issues: list[
            AuditResultValidationIssue
        ] = []

        seen: set[
            tuple[
                str,
                str | None,
                str | None,
                str | None,
            ]
        ] = set()

        for issue in (
            state.issues
        ):
            key = (
                issue.type,
                (
                    issue
                    .requirement_id
                ),
                (
                    issue
                    .artifact_id
                ),
                (
                    issue
                    .detail
                ),
            )

            if (
                key
                in seen
            ):
                continue

            seen.add(
                key
            )

            unique_issues.append(
                issue
            )

        raise (
            AuditResultCanonicalizationError(
                tuple(
                    unique_issues
                )
            )
        )

    return (
        CandidateAuditResult(
            requirements=(
                canonical
            ),
        )
    )

