import errno
from pathlib import Path

import pytest

from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    verification_preflight_failure_path,
)
from long_agent_orchestrator.verification_recovery import (
    VerificationRecoveryIntegrityError,
    build_verification_recovery_identity,
    create_verification_recovery_episode,
    is_recoverable_verification_infrastructure,
    load_verification_recovery_episode,
    record_verification_recovery_result,
    reserve_verification_recovery_attempt,
    run_bounded_verification_recovery,
)

COMMAND = "python --version"


def _result(
    repository: Path,
    *,
    status: str = "setup_error",
    passed: bool = False,
    failure_cause: str | None = "transient_launcher_error",
    launcher_errno: int | None = errno.EAGAIN,
    stdout: str = "",
    completed_at: str = "2026-08-24T00:00:01+00:00",
) -> VerificationRunResult:
    command_failure_cause = failure_cause
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-24T00:00:00+00:00",
        completed_at=completed_at,
        status=status,
        passed=passed,
        commands=(
            VerificationCommandResult(
                command=COMMAND,
                executed_command=COMMAND,
                status=status,
                exit_code=127 if not passed else 0,
                stdout=stdout,
                stderr="diagnostic text must not determine recovery",
                duration_seconds=0.01,
                failure_cause=command_failure_cause,
                launcher_errno=launcher_errno,
            ),
        ),
        failure_cause=failure_cause,
        launcher_errno=launcher_errno,
    )


def _episode(
    task_directory: Path,
    repository: Path,
    *,
    source: VerificationRunResult | None = None,
):
    source_result = source or _result(repository)
    identity = build_verification_recovery_identity(
        task_id="task-001",
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=1,
        commands=[COMMAND],
        source_result=source_result,
    )
    return create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=source_result,
        commands=[COMMAND],
        stage_result_kind="stage_complete",
        now=lambda: "2026-08-24T00:00:02+00:00",
    )


def test_only_typed_allowlisted_launcher_failures_are_recoverable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()

    assert is_recoverable_verification_infrastructure(
        _result(repository, launcher_errno=errno.EAGAIN)
    )
    assert is_recoverable_verification_infrastructure(
        _result(repository, launcher_errno=errno.EBUSY)
    )
    assert is_recoverable_verification_infrastructure(
        _result(repository, launcher_errno=errno.ETXTBSY)
    )
    assert not is_recoverable_verification_infrastructure(
        _result(
            repository,
            failure_cause="launcher_error",
            launcher_errno=errno.ENOENT,
        )
    )
    assert not is_recoverable_verification_infrastructure(
        _result(
            repository,
            failure_cause=None,
            launcher_errno=None,
            stdout="try again transient infrastructure failure",
        )
    )


def test_invalid_typed_metadata_fails_closed(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    inconsistent = _result(
        repository,
        failure_cause="transient_launcher_error",
        launcher_errno=errno.ENOENT,
    )

    with pytest.raises(
        VerificationRecoveryIntegrityError,
        match="allowlisted errno",
    ):
        is_recoverable_verification_infrastructure(inconsistent)


def test_reservations_are_durable_and_interrupted_slots_are_consumed(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    episode = _episode(tmp_path / "state", repository)

    first = reserve_verification_recovery_attempt(
        task_directory=tmp_path / "state",
        episode_id=episode.episode_id,
        now=lambda: "2026-08-24T00:00:03+00:00",
    )
    assert first.attempt is not None
    second = reserve_verification_recovery_attempt(
        task_directory=tmp_path / "state",
        episode_id=episode.episode_id,
        now=lambda: "2026-08-24T00:00:04+00:00",
    )
    assert second.attempt is not None
    assert second.attempt.attempt_number == 2
    assert second.episode.attempts[0].outcome == "interrupted"

    exhausted = reserve_verification_recovery_attempt(
        task_directory=tmp_path / "state",
        episode_id=episode.episode_id,
        now=lambda: "2026-08-24T00:00:05+00:00",
    )
    assert exhausted.attempt is None
    assert exhausted.episode.status == "exhausted"
    assert [item.outcome for item in exhausted.episode.attempts] == [
        "interrupted",
        "interrupted",
    ]


def test_result_must_match_the_exact_reserved_attempt(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    episode = _episode(tmp_path / "state", repository)
    reservation = reserve_verification_recovery_attempt(
        task_directory=tmp_path / "state",
        episode_id=episode.episode_id,
        now=lambda: "2026-08-24T00:00:03+00:00",
    )
    assert reservation.attempt is not None

    with pytest.raises(
        VerificationRecoveryIntegrityError,
        match="does not match the running reservation",
    ):
        record_verification_recovery_result(
            task_directory=tmp_path / "state",
            episode_id=episode.episode_id,
            attempt_id="VRATT-" + "0" * 64,
            result=_result(repository),
            commands=[COMMAND],
        )


def test_same_recovery_scope_cannot_open_fresh_budget_for_new_source(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"
    _episode(task_directory, repository)

    with pytest.raises(
        VerificationRecoveryIntegrityError,
        match="already has a different verification recovery source",
    ):
        _episode(
            task_directory,
            repository,
            source=_result(
                repository,
                completed_at="2026-08-24T00:00:09+00:00",
            ),
        )


def test_same_stable_failure_fingerprint_stops_without_retrying_again(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"
    episode = _episode(task_directory, repository)
    reservation = reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode.episode_id,
        now=lambda: "2026-08-24T00:00:03+00:00",
    )
    assert reservation.attempt is not None

    updated = record_verification_recovery_result(
        task_directory=task_directory,
        episode_id=episode.episode_id,
        attempt_id=reservation.attempt.attempt_id,
        result=_result(repository, stdout="different output is irrelevant"),
        commands=[COMMAND],
        now=lambda: "2026-08-24T00:00:04+00:00",
    )
    assert updated.status == "no_progress"
    assert updated.terminal_reason == "no_progress"


def test_recovery_result_must_use_the_existing_command_definition(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    episode = _episode(tmp_path / "state", repository)
    reservation = reserve_verification_recovery_attempt(
        task_directory=tmp_path / "state",
        episode_id=episode.episode_id,
        now=lambda: "2026-08-24T00:00:03+00:00",
    )
    assert reservation.attempt is not None
    changed = _result(repository)
    changed = VerificationRunResult(
        **{
            **changed.__dict__,
            "commands": (
                VerificationCommandResult(
                    **{
                        **changed.commands[0].__dict__,
                        "command": "python -V",
                    }
                ),
            ),
        }
    )

    with pytest.raises(
        VerificationRecoveryIntegrityError,
        match="provenance does not match",
    ):
        record_verification_recovery_result(
            task_directory=tmp_path / "state",
            episode_id=episode.episode_id,
            attempt_id=reservation.attempt.attempt_id,
            result=changed,
            commands=[COMMAND],
        )


def test_preflight_failure_is_saved_and_is_not_retried(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "state"
    episode = _episode(task_directory, repository)
    repository.rmdir()

    outcome = run_bounded_verification_recovery(
        task_directory=task_directory,
        episode_id=episode.episode_id,
        commands=[COMMAND],
        repository_path=repository,
    )
    assert outcome.result is None
    assert outcome.preflight_failure is not None
    assert outcome.episode.status == "unrepairable"
    assert outcome.episode.terminal_reason == "preflight_failure"
    assert verification_preflight_failure_path(task_directory).is_file()
    assert load_verification_recovery_episode(
        task_directory, episode.episode_id
    ).attempts == ()
