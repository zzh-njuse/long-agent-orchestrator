import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
)
from long_agent_orchestrator.verification_failure_diagnosis import (
    VerificationFailureDiagnosis,
    VerificationFailureDiagnosisError,
    VerificationFailureDiagnosticEvidence,
    build_verification_failure_diagnosis_identity,
    load_verification_failure_diagnoses,
    map_verification_failure_diagnosis,
    record_verification_failure_diagnosis,
    verification_failure_diagnosis_path,
)

COMMAND = "python -m pytest -q"


def _result(*, completed_at: str) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path="/repo",
        started_at="2026-08-24T00:00:00+00:00",
        completed_at=completed_at,
        status="failed",
        passed=False,
        commands=(
            VerificationCommandResult(
                command=COMMAND,
                executed_command=COMMAND,
                status="failed",
                exit_code=1,
                stdout="S" * 500_000,
                stderr="E" * 500_000,
                duration_seconds=1.0,
            ),
        ),
    )


def _identity(*, attempt: int, completed_at: str):
    return build_verification_failure_diagnosis_identity(
        task_id="task-1",
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=attempt,
        commands=[COMMAND],
        source_result=_result(completed_at=completed_at),
    )


def _evidence() -> tuple[VerificationFailureDiagnosticEvidence, ...]:
    return (
        VerificationFailureDiagnosticEvidence(
            kind="command_result",
            reference="verification-result.json#commands/0",
            summary="The executed command exited with status 1.",
        ),
    )


@pytest.mark.parametrize(
    ("attribution", "disposition"),
    [
        ("PRODUCT_DEFECT", "DEVELOPMENT_REPAIR"),
        ("VERIFICATION_INFRASTRUCTURE", "VERIFICATION_REPAIR"),
    ],
)
def test_controller_maps_validated_attribution_to_fixed_route(
    tmp_path: Path,
    attribution: str,
    disposition: str,
) -> None:
    diagnosis = record_verification_failure_diagnosis(
        task_directory=tmp_path,
        identity=_identity(attempt=1, completed_at="2026-08-24T00:01:00+00:00"),
        attribution=attribution,  # type: ignore[arg-type]
        evidence=_evidence(),
        rationale="Evidence-backed attribution.",
        created_at="2026-08-24T00:02:00+00:00",
    )

    decision = map_verification_failure_diagnosis(diagnosis)

    assert decision.disposition == disposition
    assert decision.automatic is True
    payload = verification_failure_diagnosis_path(tmp_path).read_text()
    assert "S" * 100 not in payload
    assert "E" * 100 not in payload


def test_unresolved_diagnosis_is_bounded_then_failure_escalates(
    tmp_path: Path,
) -> None:
    first = record_verification_failure_diagnosis(
        task_directory=tmp_path,
        identity=_identity(attempt=1, completed_at="2026-08-24T00:01:00+00:00"),
        attribution="UNRESOLVED",
        evidence=_evidence(),
        rationale="The available facts do not establish attribution.",
    )
    second = record_verification_failure_diagnosis(
        task_directory=tmp_path,
        identity=_identity(attempt=2, completed_at="2026-08-24T00:03:00+00:00"),
        attribution="UNRESOLVED",
        evidence=_evidence(),
        rationale="Attribution remains unresolved.",
    )

    assert map_verification_failure_diagnosis(first).disposition == "DIAGNOSIS_RETRY"
    final = map_verification_failure_diagnosis(second)
    assert final.disposition == "FAILURE_ESCALATION"
    assert final.automatic is False

    with pytest.raises(
        VerificationFailureDiagnosisError,
        match="bound is exhausted",
    ):
        record_verification_failure_diagnosis(
            task_directory=tmp_path,
            identity=_identity(
                attempt=3,
                completed_at="2026-08-24T00:04:00+00:00",
            ),
            attribution="UNRESOLVED",
            evidence=_evidence(),
            rationale="Still unresolved.",
        )


def test_diagnosis_is_idempotent_for_same_source_result(tmp_path: Path) -> None:
    identity = _identity(attempt=1, completed_at="2026-08-24T00:01:00+00:00")
    first = record_verification_failure_diagnosis(
        task_directory=tmp_path,
        identity=identity,
        attribution="UNRESOLVED",
        evidence=_evidence(),
        rationale="Unresolved.",
    )
    repeated = record_verification_failure_diagnosis(
        task_directory=tmp_path,
        identity=identity,
        attribution="PRODUCT_DEFECT",
        evidence=_evidence(),
        rationale="A conflicting retry cannot rewrite history.",
    )

    assert repeated == first
    assert len(load_verification_failure_diagnoses(tmp_path).diagnoses) == 1


def test_identity_rejects_nonfailed_and_wrong_command_results() -> None:
    result = _result(completed_at="2026-08-24T00:01:00+00:00")
    with pytest.raises(
        VerificationFailureDiagnosisError,
        match="command provenance",
    ):
        build_verification_failure_diagnosis_identity(
            task_id="task-1",
            plan_revision=1,
            stage_id="stage-001",
            development_attempt=1,
            commands=["different command"],
            source_result=result,
        )


def test_schema_rejects_unknown_route_and_unbounded_evidence(
    tmp_path: Path,
) -> None:
    diagnosis = record_verification_failure_diagnosis(
        task_directory=tmp_path,
        identity=_identity(attempt=1, completed_at="2026-08-24T00:01:00+00:00"),
        attribution="UNRESOLVED",
        evidence=_evidence(),
        rationale="Unresolved.",
    )
    payload = diagnosis.model_dump(mode="json")
    payload["requested_route"] = "arbitrary_transition"
    with pytest.raises(ValidationError):
        VerificationFailureDiagnosis.model_validate(payload)
    with pytest.raises(ValidationError):
        VerificationFailureDiagnosticEvidence(
            kind="command_result",
            reference="verification-result.json",
            summary="x" * 1001,
        )

    path = verification_failure_diagnosis_path(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["diagnoses"][0]["diagnosis_attempt"] = 2
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(
        VerificationFailureDiagnosisError,
        match="invalid verification failure diagnosis history",
    ):
        load_verification_failure_diagnoses(tmp_path)
