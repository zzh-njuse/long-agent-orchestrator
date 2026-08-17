"""Model-facing semantic proposal contract for the structured finalizer.

One finalizer verdict now has two representations:

    FinalizerSemanticProposal  (model-owned semantic judgment, emitted as
                                Claude ``structured_output`` against a
                                provider-friendly schema)
        ->
    canonicalize_finalizer_proposal
                               (Controller-owned mechanical compiler)
        ->
    FinalizerResultDocument    (strict internal protocol, still validated
                                by ``validate_finalizer_result_document``)

Ownership principle, mirroring the Final Audit canonicalization:

    MODEL JUDGES.
    CONTROLLER REPRESENTS.
    VALIDATOR CHECKS.

The model never authors mechanical protocol representation. The
provider-facing schema contains no ``schema_version`` echo, no
required-nullable field, no JSON-null discipline for the acceptance gap,
the human request, or section titles, and no mutually-exclusive
``anyOf``/``const`` branch coupling. The Controller fills all mechanical
representation (``schema_version``, JSON nulls, the exact-null coupling)
while compiling the strict internal document.

The canonicalizer never guesses semantic intent and never repairs one
verdict into another: every inconsistent proposal fails closed with a
precise actionable reason for the existing bounded protocol-correction
mechanism. The human-request verification gate also stays
Controller-side: the model only proposes a request.

This module does not weaken or replace
``validate_finalizer_result_document``. The compiled document always
passes through that strict validator, so the validator remains able to
catch canonicalizer defects.
"""

from __future__ import annotations

from typing import Literal, NoReturn

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
)

from long_agent_orchestrator.finalizer_result import (
    _RESERVED_ADDITIONAL_TITLES,
    SCHEMA_VERSION,
    FinalizerResultDocument,
    FinalizerResultSchemaError,
    FinalizerSectionTarget,
    validate_finalizer_result_document,
)

AcceptanceStatus = Literal[
    "satisfied",
    "incomplete",
]


class FinalizerProposalSchemaError(
    FinalizerResultSchemaError
):
    """Semantic proposal violates the provider-facing proposal schema."""


class FinalizerProposalCanonicalizationError(
    FinalizerResultSchemaError
):
    """Semantic proposal is inconsistent with its own semantics or with
    Controller-authoritative state.

    Every rejection is a precise actionable issue intended for the
    existing bounded protocol-correction mechanism. The canonicalizer
    never guesses an intended verdict and never repairs one semantic
    verdict into another.
    """


class FinalizerHumanRequestProposal(
    BaseModel
):
    """Proposed human decision request.

    Fill question, recommendation, and fallback with meaningful text
    only when ``human_request_needed`` is true; leave them absent or
    empty otherwise. An empty field means "not proposed", never a
    placeholder sentinel.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    question: str = ""
    recommendation: str = ""
    fallback: str = ""


class FinalizerSectionProposal(
    BaseModel
):
    """One ordered unit of flexible technical narrative.

    Omit ``title`` (or leave it empty) when the section needs no
    heading; target ``additional`` always requires a meaningful
    single-line title that is not a reserved HANDOFF heading.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    target: FinalizerSectionTarget

    title: str = ""

    markdown: str = Field(
        min_length=1,
    )


class FinalizerSemanticProposal(
    BaseModel
):
    """Semantic finalizer judgment for one stage.

    Contains only semantic and presentation fields with a positive
    vocabulary. State the acceptance judgment directly through
    ``acceptance_status`` and supply the concrete gap text exactly when
    acceptance is incomplete. The orchestrator owns every runtime
    control field; unknown fields are rejected outright.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    summary: str = Field(
        min_length=1,
    )

    sections: tuple[
        FinalizerSectionProposal,
        ...,
    ] = ()

    acceptance_status: AcceptanceStatus

    acceptance_gap_reason: str = ""

    human_request_needed: bool

    human_request: (
        FinalizerHumanRequestProposal
    ) = Field(
        default_factory=(
            FinalizerHumanRequestProposal
        ),
    )


def finalizer_semantic_proposal_json_schema(
) -> dict[
    str,
    object,
]:
    """Return the provider-facing schema for the semantic proposal.

    This is the ONLY schema sent to the model for the structured
    finalizer. It intentionally shares nothing with the strict internal
    ``finalizer_result_json_schema``: no ``schema_version`` echo, no
    required-nullable field, no null branch for the acceptance gap, the
    human request, or section titles, and no top-level acceptance
    ``anyOf``/``const`` branch discipline.
    """

    return (
        FinalizerSemanticProposal
        .model_json_schema()
    )


def parse_finalizer_semantic_proposal(
    payload: object,
) -> FinalizerSemanticProposal:
    """Strictly parse one model-authored semantic proposal."""

    try:
        return (
            FinalizerSemanticProposal
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            FinalizerProposalSchemaError(
                "semantic proposal schema violated: "
                + f"{exc}"
            )
        ) from exc


def _reject(
    reason: str,
) -> NoReturn:
    raise (
        FinalizerProposalCanonicalizationError(
            "semantic proposal rejected: "
            + reason
        )
    )


def _normalized_gap_text(
    value: str,
) -> str:
    """Drop only the exact legacy ``"null"`` string sentinel.

    Some structured-output providers serialize an intended JSON null as
    the literal string ``"null"`` — the observed R2 failure encoding.
    Under the proposal contract the model is never required to emit that
    sentinel, but a residual habit must not fabricate a contradictory
    gap either. Normalization mirrors the internal validator's
    long-standing exact-sentinel rule: every other string is real
    content. (The old boundary rejected these candidates provider-side
    before this rule could ever run; the new boundary finally lets it.)
    """

    if value.strip().casefold() == "null":
        return ""

    return value


def _canonicalize_sections(
    proposal: FinalizerSemanticProposal,
) -> list[dict[str, object]]:
    """Compile narrative sections, or fail closed on invalid titles.

    A missing or blank title is a mechanical representation detail: it
    canonicalizes to the internal ``None`` title for every target except
    ``additional``. Semantic title rules (``additional`` requires a
    meaningful non-empty title; reserved HANDOFF headings stay reserved;
    single-line titles) are enforced, never repaired.
    """

    canonical: list[
        dict[str, object]
    ] = []

    for index, section in (
        enumerate(
            proposal.sections
        )
    ):
        location = (
            f"sections[{index}]"
        )

        if not section.markdown.strip():
            _reject(
                f"{location}.markdown "
                "must not be blank"
            )

        title: str | None = None

        if section.title.strip():
            if (
                "\n" in section.title
                or "\r" in section.title
            ):
                _reject(
                    f"{location}.title must "
                    "be a single line"
                )

            title = section.title

        if section.target == "additional":
            if title is None:
                _reject(
                    f"{location}.title is "
                    "required when target "
                    "is additional"
                )

            if (
                title
                .strip()
                .casefold()
                in _RESERVED_ADDITIONAL_TITLES
            ):
                _reject(
                    f"{location}.title "
                    "conflicts with a "
                    "reserved HANDOFF "
                    "section"
                )

        canonical.append(
            {
                "target": section.target,
                "title": title,
                "markdown": (
                    section.markdown
                ),
            }
        )

    return canonical


def canonicalize_finalizer_proposal(
    *,
    proposal: FinalizerSemanticProposal,
    verification_passed: bool,
) -> FinalizerResultDocument:
    """Compile one semantic proposal into the strict internal protocol.

    Mechanical representation only: ``schema_version``, the internal
    boolean verdict, JSON nulls, and the exact-null coupling are all
    Controller-owned. Fails closed on every semantic inconsistency,
    including a human request that current authoritative verification
    state does not permit. Never guesses intent and never repairs one
    verdict into another.
    """

    if not proposal.summary.strip():
        _reject(
            "summary must not be blank"
        )

    sections = _canonicalize_sections(
        proposal
    )

    acceptance_incomplete = (
        proposal.acceptance_status
        == "incomplete"
    )

    acceptance_gap_reason: str | None = None

    proposed_gap = _normalized_gap_text(
        proposal.acceptance_gap_reason
    )

    if acceptance_incomplete:
        if not proposed_gap.strip():
            _reject(
                "acceptance_gap_reason is "
                "required when "
                "acceptance_status is "
                "incomplete"
            )

        acceptance_gap_reason = (
            proposal
            .acceptance_gap_reason
        )
    elif proposed_gap.strip():
        _reject(
            "acceptance_gap_reason "
            "must be omitted when "
            "acceptance_status is "
            "satisfied"
        )

    human_request_fields = (
        proposal.human_request.question,
        (
            proposal
            .human_request
            .recommendation
        ),
        proposal.human_request.fallback,
    )

    any_human_request_field = any(
        field.strip()
        for field in (
            human_request_fields
        )
    )

    if (
        proposal.human_request_needed
        and acceptance_incomplete
    ):
        _reject(
            "human_request must not "
            "be proposed when "
            "acceptance_status is "
            "incomplete"
        )

    human_request: (
        dict[str, object]
        | None
    ) = None

    if proposal.human_request_needed:
        if not all(
            field.strip()
            for field in (
                human_request_fields
            )
        ):
            _reject(
                "human_request requires "
                "non-empty question, "
                "recommendation, and "
                "fallback when "
                "human_request_needed "
                "is true"
            )

        # Controller-side authority gate: the model only proposes a
        # human request. Current authoritative verification state
        # decides whether that proposal is permitted at all.
        if not verification_passed:
            raise (
                FinalizerProposalCanonicalizationError(
                    "semantic proposal rejected: "
                    "structured finalizer "
                    "human_request requires "
                    "passed external "
                    "verification"
                )
            )

        human_request = {
            "question": (
                proposal
                .human_request
                .question
            ),
            "recommendation": (
                proposal
                .human_request
                .recommendation
            ),
            "fallback": (
                proposal
                .human_request
                .fallback
            ),
        }
    elif any_human_request_field:
        # Deterministic fail-closed policy: request fields populated
        # while human_request_needed is false contradict the stated
        # judgment, so the proposal is rejected outright rather than
        # silently upgraded or dropped.
        _reject(
            "human_request fields "
            "must be omitted when "
            "human_request_needed "
            "is false"
        )

    canonical_payload: dict[
        str,
        object,
    ] = {
        "schema_version": (
            SCHEMA_VERSION
        ),
        "summary": proposal.summary,
        "sections": sections,
        "current_stage_acceptance_incomplete": (
            acceptance_incomplete
        ),
        "acceptance_gap_reason": (
            acceptance_gap_reason
        ),
        "human_request": (
            human_request
        ),
    }

    # The strict internal validator stays authoritative: a canonicalizer
    # defect must still be caught here, after every semantic rejection.
    return (
        validate_finalizer_result_document(
            canonical_payload
        )
    )
