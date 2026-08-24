"""Pure, observation-only failure classification.

The classifier translates trusted durable signal values into the frozen
seven-class failure taxonomy. It has no filesystem, clock, model, routing, or
budget dependency. A classification is descriptive: callers may render it,
but it grants no lifecycle authority.

Legacy scalar signals are intentionally accepted. Where they do not carry
enough provenance to distinguish plausible causes, the result is
UNKNOWN_FAILURE with ambiguous=True. That is different from None: None means
the current facts describe normal execution, completion, or a human wait
rather than a failure.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, get_args

FailureClass = Literal[
    "PRODUCT_DEFECT",
    "VERIFICATION_INFRASTRUCTURE",
    "VERIFICATION_FAILURE",
    "ENVIRONMENT_FAILURE",
    "AUDIT_PROTOCOL_FAILURE",
    "CONTROL_PLANE_FAILURE",
    "UNKNOWN_FAILURE",
]

FAILURE_CLASS_VALUES: tuple[FailureClass, ...] = get_args(FailureClass)

FailureConfidence = Literal[
    "deterministic",
    "weak",
]

FailureSignalName = Literal[
    "failure_kind",
    "last_stage_result",
    "human_required_reason",
    "status",
    "pending_input_type",
    "preflight_failure_category",
    "verification_status",
    "audit_verdict",
    "human_verification_status",
    "verification_artifact_error",
    "requirement_state_artifact_error",
]


@dataclass(frozen=True)
class FailureSignal:
    """One immutable typed fact used by a classification."""

    name: FailureSignalName
    value: str


@dataclass(frozen=True)
class FailureSignalSnapshot:
    """The bounded structured input accepted by classify_failure."""

    failure_kind: str | None = None
    last_stage_result: str | None = None
    human_required_reason: str | None = None
    status: str | None = None
    pending_input_type: str | None = None
    preflight_failure_category: str | None = None
    verification_status: str | None = None
    audit_verdict: str | None = None
    human_verification_status: str | None = None
    verification_artifact_error: str | None = None
    requirement_state_artifact_error: str | None = None

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, object],
    ) -> FailureSignalSnapshot:
        """Project legacy/state mappings without mutating or retaining them."""

        def optional_string(key: str) -> str | None:
            value = values.get(key)
            return value if isinstance(value, str) else None

        return cls(
            failure_kind=optional_string("failure_kind"),
            last_stage_result=optional_string("last_stage_result"),
            human_required_reason=optional_string("human_required_reason"),
            status=optional_string("status"),
            pending_input_type=optional_string("pending_input_type"),
            preflight_failure_category=optional_string("preflight_failure_category"),
            verification_status=optional_string("verification_status"),
            audit_verdict=optional_string("audit_verdict"),
            human_verification_status=optional_string("human_verification_status"),
            verification_artifact_error=optional_string("verification_artifact_error"),
            requirement_state_artifact_error=optional_string("requirement_state_artifact_error"),
        )


@dataclass(frozen=True)
class FailureClassification:
    """A semantic judgment with the exact facts that grounded it."""

    failure_class: FailureClass
    confidence: FailureConfidence
    ambiguous: bool
    reason: str
    signals: tuple[FailureSignal, ...]


@dataclass(frozen=True)
class _Rule:
    failure_class: FailureClass
    confidence: FailureConfidence = "deterministic"
    ambiguous: bool = False


def _ambiguous_unknown() -> _Rule:
    return _Rule(
        failure_class="UNKNOWN_FAILURE",
        confidence="weak",
        ambiguous=True,
    )


_PRODUCT = _Rule("PRODUCT_DEFECT")
_VERIFICATION_INFRASTRUCTURE = _Rule("VERIFICATION_INFRASTRUCTURE")
_VERIFICATION_FAILURE = _Rule("VERIFICATION_FAILURE")
_ENVIRONMENT = _Rule("ENVIRONMENT_FAILURE")
_AUDIT_PROTOCOL = _Rule("AUDIT_PROTOCOL_FAILURE")
_CONTROL_PLANE = _Rule("CONTROL_PLANE_FAILURE")
_UNKNOWN = _ambiguous_unknown()


_FAILURE_KIND_RULES: dict[str, _Rule | None] = {
    "rate_limited": _ENVIRONMENT,
    "api_error": _ENVIRONMENT,
    "api_quota_exhausted": _ENVIRONMENT,
    "api_subscription_invalid": _ENVIRONMENT,
    "api_account_frozen": _ENVIRONMENT,
    "api_account_blocked": _ENVIRONMENT,
    "timeout": _UNKNOWN,
    "idle_timeout": _UNKNOWN,
    "model_progress_timeout": _UNKNOWN,
    "tool_execution_timeout": _UNKNOWN,
    "process_error": _UNKNOWN,
    "permission_denied": _UNKNOWN,
    "invalid_json": _UNKNOWN,
    "unknown": _UNKNOWN,
    "plan_invalid": _CONTROL_PLANE,
    "plan_incomplete": _CONTROL_PLANE,
    "plan_blocked": _CONTROL_PLANE,
    "plan_revision_invalid": _CONTROL_PLANE,
    "plan_revision_resolution_invalid": _CONTROL_PLANE,
    "requirement_revision_invalid": _CONTROL_PLANE,
    "verification_invalid": _VERIFICATION_INFRASTRUCTURE,
    # Enforcement boundaries and non-blocking pauses are not failures by
    # themselves. The underlying failed objective, if any, is classified
    # from its own durable signal.
    "budget_exhausted": None,
    "max_turns": None,
    "context_limit": None,
}

_STAGE_RESULT_RULES: dict[str, _Rule | None] = {
    "verification_rejected": _VERIFICATION_INFRASTRUCTURE,
    "verification_invalid": _VERIFICATION_INFRASTRUCTURE,
    "verification_failed": _VERIFICATION_FAILURE,
    "verification_timeout": _UNKNOWN,
    "verification_setup_error": _UNKNOWN,
    "finalizer_stage_acceptance_incomplete": _PRODUCT,
    "finalizer_development_required": _PRODUCT,
    "plan_invalid": _CONTROL_PLANE,
    "plan_incomplete": _CONTROL_PLANE,
    "plan_blocked": _CONTROL_PLANE,
    "plan_revision_invalid": _CONTROL_PLANE,
    "plan_revision_resolution_invalid": _CONTROL_PLANE,
    "requirement_revision_invalid": _CONTROL_PLANE,
    "interrupted": _ENVIRONMENT,
    "api_retry_exhausted": _ENVIRONMENT,
    "no_marker": _UNKNOWN,
    "stage_result_invalid": _UNKNOWN,
    "structured_finalizer_invalid": _UNKNOWN,
    "handoff_invalid": _UNKNOWN,
    "recovery_incomplete": _UNKNOWN,
    "stage_complete": None,
    "task_complete": None,
    "plan_exhausted": None,
    "budget_exhausted": None,
    "max_turns": None,
    "context_limit": None,
    "human_required": None,
    "plan_revision_pending_input": None,
    "completion_audit_pending_input": None,
    "human_verification_pending_input": None,
    "task_complete_pending_input": None,
}

_ESCALATION_RULES: dict[str, _Rule | None] = {
    "repair_limit_reached": _PRODUCT,
    "audit_protocol_failed": _AUDIT_PROTOCOL,
    "verification_environment_unavailable": _ENVIRONMENT,
    "verification_infrastructure_unresolved": (
        _VERIFICATION_INFRASTRUCTURE
    ),
    "verification_recovery_state_invalid": (
        _CONTROL_PLANE
    ),
    "development_blocked": _UNKNOWN,
    # These are non-failure human request semantics.
    "requirement_revision_required": None,
    "human_decision_required": None,
}

_PREFLIGHT_RULES: dict[str, _Rule] = {
    "command_policy": _VERIFICATION_INFRASTRUCTURE,
    "verifier_contract": _VERIFICATION_INFRASTRUCTURE,
    "setup_precondition": _VERIFICATION_INFRASTRUCTURE,
}

_VERIFICATION_RULES: dict[str, _Rule | None] = {
    "passed": None,
    "failed": _VERIFICATION_FAILURE,
    "timeout": _UNKNOWN,
    "setup_error": _UNKNOWN,
    "rejected": _VERIFICATION_INFRASTRUCTURE,
}

_AUDIT_RULES: dict[str, _Rule | None] = {
    "verified": None,
    "not_required": None,
    "confirmed_gap": _PRODUCT,
    "insufficient_evidence": _UNKNOWN,
}

_HUMAN_VERIFICATION_RULES: dict[str, _Rule | None] = {
    "pending": None,
    "verified": None,
    "rejected": _PRODUCT,
    "not_required": None,
    "deferred": None,
}

_VERIFICATION_ARTIFACT_ERROR_RULES: dict[str, _Rule] = {
    "preflight_artifact_invalid": _VERIFICATION_INFRASTRUCTURE,
    "verification_result_artifact_invalid": (_VERIFICATION_INFRASTRUCTURE),
}

_REQUIREMENT_STATE_ARTIFACT_ERROR_RULES: dict[str, _Rule] = {
    "requirement_state_invalid": _CONTROL_PLANE,
}

_UNCONDITIONAL_NO_FAILURE_STATUSES = frozenset(
    {
        "completed",
        "waiting_input",
    }
)


@dataclass(frozen=True)
class _Candidate:
    rule: _Rule
    signal: FailureSignal


def _candidate(
    *,
    name: FailureSignalName,
    value: str | None,
    rules: Mapping[str, _Rule | None],
    unknown_is_failure: bool,
) -> _Candidate | None:
    if value is None:
        return None

    if value in rules:
        rule = rules[value]
        if rule is None:
            return None
    elif unknown_is_failure:
        rule = _UNKNOWN
    else:
        return None

    return _Candidate(
        rule=rule,
        signal=FailureSignal(
            name=name,
            value=value,
        ),
    )


def _assessment(
    *,
    name: FailureSignalName,
    value: str | None,
    rules: Mapping[str, _Rule | None],
    unknown_is_failure: bool,
) -> tuple[_Candidate | None, bool]:
    """Return a candidate and whether the value is a known non-failure."""

    candidate = _candidate(
        name=name,
        value=value,
        rules=rules,
        unknown_is_failure=unknown_is_failure,
    )
    known_non_failure = value is not None and value in rules and rules[value] is None
    return candidate, known_non_failure


def _combine_candidates(
    candidates: list[_Candidate],
) -> FailureClassification | None:
    if not candidates:
        return None

    classes = {candidate.rule.failure_class for candidate in candidates}
    if len(classes) != 1:
        return FailureClassification(
            failure_class="UNKNOWN_FAILURE",
            confidence="weak",
            ambiguous=True,
            reason="conflicting_failure_signals",
            signals=tuple(candidate.signal for candidate in candidates),
        )

    first = candidates[0]
    ambiguous = any(candidate.rule.ambiguous for candidate in candidates)
    confidence: FailureConfidence = "weak" if ambiguous else "deterministic"
    return FailureClassification(
        failure_class=first.rule.failure_class,
        confidence=confidence,
        ambiguous=ambiguous,
        reason=first.signal.value,
        signals=tuple(candidate.signal for candidate in candidates),
    )


def _classify_escalation(
    snapshot: FailureSignalSnapshot,
) -> FailureClassification | None:
    reason = snapshot.human_required_reason

    if reason is None:
        return FailureClassification(
            failure_class="UNKNOWN_FAILURE",
            confidence="weak",
            ambiguous=True,
            reason="human_required_without_reason",
            signals=(
                FailureSignal(
                    name="status",
                    value="human_required",
                ),
            ),
        )

    candidate = _candidate(
        name="human_required_reason",
        value=reason,
        rules=_ESCALATION_RULES,
        unknown_is_failure=True,
    )
    if candidate is None:
        return None
    return _combine_candidates([candidate])


def _collect_failure_candidates(
    snapshot: FailureSignalSnapshot,
) -> tuple[list[_Candidate], bool]:
    candidates: list[_Candidate] = []
    explicit_non_failure = False

    def add(
        *,
        name: FailureSignalName,
        value: str | None,
        rules: Mapping[str, _Rule | None],
        marks_non_failure: bool = False,
    ) -> None:
        nonlocal explicit_non_failure

        candidate, known_non_failure = _assessment(
            name=name,
            value=value,
            rules=rules,
            unknown_is_failure=True,
        )
        if candidate is not None:
            candidates.append(candidate)
        if marks_non_failure and known_non_failure:
            explicit_non_failure = True

    add(
        name="verification_artifact_error",
        value=snapshot.verification_artifact_error,
        rules=_VERIFICATION_ARTIFACT_ERROR_RULES,
    )
    add(
        name="requirement_state_artifact_error",
        value=snapshot.requirement_state_artifact_error,
        rules=_REQUIREMENT_STATE_ARTIFACT_ERROR_RULES,
    )
    add(
        name="preflight_failure_category",
        value=snapshot.preflight_failure_category,
        rules=_PREFLIGHT_RULES,
    )
    add(
        name="verification_status",
        value=snapshot.verification_status,
        rules=_VERIFICATION_RULES,
    )
    add(
        name="audit_verdict",
        value=snapshot.audit_verdict,
        rules=_AUDIT_RULES,
    )
    add(
        name="human_verification_status",
        value=snapshot.human_verification_status,
        rules=_HUMAN_VERIFICATION_RULES,
    )

    # A snapshot without lifecycle status is useful for focused callers and
    # legacy tests. In a real state projection the escalation reason is current
    # only while status is human_required; stale reasons are otherwise ignored.
    if snapshot.status is None:
        add(
            name="human_required_reason",
            value=snapshot.human_required_reason,
            rules=_ESCALATION_RULES,
            marks_non_failure=True,
        )

    stage_result = snapshot.last_stage_result
    if stage_result is not None and stage_result.startswith("error:"):
        embedded_kind = stage_result.removeprefix("error:")
        candidate, known_non_failure = _assessment(
            name="last_stage_result",
            value=embedded_kind,
            rules=_FAILURE_KIND_RULES,
            unknown_is_failure=True,
        )
        if candidate is not None:
            candidates.append(
                _Candidate(
                    rule=candidate.rule,
                    signal=FailureSignal(
                        name="last_stage_result",
                        value=stage_result,
                    ),
                )
            )
        if known_non_failure:
            explicit_non_failure = True
    else:
        add(
            name="last_stage_result",
            value=stage_result,
            rules=_STAGE_RESULT_RULES,
            marks_non_failure=True,
        )

    add(
        name="failure_kind",
        value=snapshot.failure_kind,
        rules=_FAILURE_KIND_RULES,
        marks_non_failure=True,
    )
    return candidates, explicit_non_failure


def classify_failure(
    snapshot: FailureSignalSnapshot | Mapping[str, object],
) -> FailureClassification | None:
    """Classify current structured facts without I/O, mutation, or routing."""

    if not isinstance(snapshot, FailureSignalSnapshot):
        snapshot = FailureSignalSnapshot.from_mapping(snapshot)

    # Completion and a real pending-input state are lifecycle facts, not
    # failures. pending_input_type cannot prove a request because legacy states
    # default it to stage_decision even when no request exists.
    if snapshot.status in _UNCONDITIONAL_NO_FAILURE_STATUSES:
        return None

    # human_required is a terminal macro whose structured reason is the current
    # authority-bearing explanation. Authorization/decision requests are not
    # failures; an absent or legacy unknown reason is conservatively UNKNOWN.
    if snapshot.status == "human_required":
        return _classify_escalation(snapshot)

    candidates, explicit_non_failure = _collect_failure_candidates(snapshot)
    classification = _combine_candidates(candidates)
    if classification is not None:
        return classification

    if snapshot.status == "blocked" and not explicit_non_failure:
        return FailureClassification(
            failure_class="UNKNOWN_FAILURE",
            confidence="weak",
            ambiguous=True,
            reason="blocked_without_typed_cause",
            signals=(
                FailureSignal(
                    name="status",
                    value="blocked",
                ),
            ),
        )

    return None
