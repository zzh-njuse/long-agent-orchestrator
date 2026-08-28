# Recovery Reachability: Second Post-Review Correction

## Status and baseline

- Status: `complete` (all four corrections fixed forward; see the ledger below)
- Required baseline: `d361ee9`
- Implementation method: fix-forward commits only; do not amend, reset, rebase,
  or rewrite the completed A2-A4 and first correction history.
- Scope: close the four independently verified gaps below. Do not redesign the
  Backend port, Task Pack SDK, or unrelated recovery domains.

## Frozen semantic decision

External verification command execution is **at least once**, not exactly once.
If the process dies after a command has produced external effects but before its
result is durably bound, replay may run the command again. The Controller must
guarantee instead that:

- one durably bound verification result is authoritative;
- that terminal result is applied to PLAN progress at most once;
- replay never skips a required verification merely because PLAN/state advanced;
- the transaction converges idempotently after every durable write boundary.

Remove or correct every claim that provider-command execution itself is exactly
once or cannot be duplicated. Preserve the existing lost-execution regression,
but name and document it as at-least-once behavior. A future Task Pack may declare
`replay_safe` or request `manual_on_uncertain`; neither policy is implemented here.

## C1 - One request-aware PLAN recovery admission path

The deep projection currently treats a schema-valid snapshot as usable without
canonical verification preflight. It also runs before CLI `--plan-file` and
`--approve` arguments are included, so a valid human candidate is rejected when
no mechanical source exists.

Implement one read-only PLAN recovery admission service used by status projection,
CLI gating, and `recover_plan`. It must:

- evaluate snapshot, immutable prior revisions, and an optional human candidate
  through the same strict schema/task binding and canonical no-execution
  verification-definition preflight;
- accept request context (`candidate_path`, `approve_candidate`) at command time;
- let status evaluate the no-candidate request honestly: no immediately executable
  source means inadmissible with a reason saying a candidate is required;
- let CLI re-evaluate with the supplied candidate before rejecting the request;
- require explicit approval for a human candidate;
- apply strict provable-history checks to a human candidate and conservative
  attempt-bound adoption to mechanical sources;
- return or identify the selected admitted source so `recover_plan` does not apply
  a differently validated source; preserve the lock-based TOCTOU boundary;
- never advertise `recover-plan` when every available mechanical source fails
  canonical preflight.

Do not solve this by weakening the CLI gate, duplicating predicates, or allowing
the service to return `choice_required` after an action was advertised as directly
executable.

Required regressions:

1. A forbidden-command snapshot as the only source is not advertised and is not
   made authoritative.
2. A forbidden immutable prior revision is likewise rejected.
3. With no mechanical source, a valid `--plan-file ... --approve` request reaches
   the service and recovers PLAN.
4. The same candidate without approval and an invalid candidate both fail before
   authority mutation with the shared reasons.

## C2 - Corrupt recovery ledger must not erase history

`_ledger_attempt_lower_bounds` currently catches every loader error and returns an
empty mapping. Distinguish a genuinely absent/empty ledger from an unreadable,
schema-invalid, or contradictory ledger. Invalid durable history must fail closed;
it must never become an empty attempt lower bound.

Propagate one typed/reasoned rejection through the shared admission service, CLI,
and `recover_plan`. On rejection, PLAN bytes, state bytes, ledger bytes, audit,
usage, attempts, and history must remain unchanged. Do not silently repair or
discard the ledger in this correction.

Add a negative fixture with a corrupt ledger plus an otherwise valid approved
candidate whose attempts are below the previously intended bound. Assert rejection
and byte-for-byte non-mutation.

## C3 - Align verification replay contract and evidence

Keep the phase-explicit F2 transaction and its no-skip behavior, but align code
comments, tests, correction ledgers, completion reports, and architecture prose
with the frozen at-least-once decision. In particular, the crash after command
execution and before result persistence must explicitly assert two provider
attempts are permitted, one durable result is authoritative, and progress is
applied once. Do not call the second attempt an exactly-once execution.

Search all changed/current recovery documents and production comments for
contradictory phrases such as `exactly once`, `no duplicate verification`, and
`run ... once`; retain such language only when it refers precisely to durable
terminal delivery/application rather than provider command attempts.

## C4 - Atomic mutable transaction journals

The four mutable journals currently overwrite JSON with `Path.write_text`, while
some comments call the operation atomic. Convert these writers to the repository's
existing `runtime_json.atomic_write_json` (or one equally tested shared primitive):

- verification revision transaction;
- verification recovery reconstruction (R2);
- PLAN reconciliation/recovery (R3);
- requirement authority repair (R4).

Preserve each journal schema and loader compatibility. A crash before atomic
replace must leave the prior valid phase; a crash after replace must expose the
new valid phase. A torn/truncated journal must not be an outcome of the writer.
Temporary files must be cleaned up on ordinary exceptions.

Add fault-injection tests around replacement for initial intent and later phase
advances. Replay from the surviving old/new phase must converge without duplicate
audit, progress, revision creation, or durable verification result application.

## Implementation and commit sequence

1. `fix: unify request-aware PLAN recovery admission` (C1).
2. `fix: fail closed on invalid PLAN recovery history` (C2).
3. `docs: freeze at-least-once verification execution semantics` (C3; include
   necessary test/comment renames).
4. `fix: atomically persist recovery transaction journals` (C4).
5. `docs: record second post-review correction evidence` (factual ledgers only).

Use fix-forward commits; combining adjacent commits is allowed only if the final
history still makes each correction and its tests independently reviewable.

## Verification gates

Run focused tests first, including all new regressions and:

```bash
uv run pytest -q tests/test_recovery_action_eligibility.py tests/test_plan_recovery_admission.py tests/test_verification_revision_crash_safety.py tests/test_repair_transaction_fault_injection.py tests/test_recovery_action_registry.py
```

Then run, in order:

```bash
uv run pytest -q
uv run ruff check .
uv run mypy src
git diff --check d361ee9..HEAD
git status --short
```

Completion requires all gates green and an empty working tree. Report exact
fix-forward hashes, focused/full counts, the request-aware candidate proof, the
forbidden-source proof, corrupt-ledger byte-preservation proof, atomic journal

## Ledger

| Correction | State | Evidence |
| --- | --- | --- |
| C1 | complete (2026-08-28, `63a9613`) | `evaluate_plan_recovery_sources` in `plan_recovery.py`: one read-only request-aware admission service for the runtime snapshot, immutable prior revisions, and an optional human candidate — strict schema/task binding plus canonical no-execution verification preflight for every source, explicit approval plus strict provable-history rules for a candidate, conservative ledger-attempt adoption on a copy for mechanical sources. Status projection (`recovery_action_eligibility`), the CLI gate (re-evaluates with `--plan-file`/`--approve` before rejecting in the blocked-with-invalid-PLAN domain), and `recover_plan` all call it; the service returns the one admitted source, so the applied document is exactly the validated document. Regressions (`tests/test_plan_recovery_request_admission.py`): a sole forbidden-command snapshot and a sole forbidden prior revision are neither advertised nor applied; a valid `--plan-file ... --approve` request with no mechanical source recovers through the CLI; missing approval and an invalid candidate fail before authority mutation with the shared reasons. |
| C2 | complete (2026-08-28, `7198fc4`) | `_ledger_attempt_lower_bounds` distinguishes a genuinely absent ledger (empty bounds) from an unreadable/schema-invalid/integrity-contradictory one. The typed `invalid_history` rejection propagates through the service (nothing is admissible — not even an approved candidate, because provable history cannot be established), the CLI gate (exit 2, shared reason), and `recover_plan` (raises before any write). The corrupt-ledger fixture proves rejection with byte-for-byte preservation of PLAN absence, state, ledger, and audit — invalid history never becomes empty attempt bounds. |
| C3 | complete (2026-08-28, `de9d1bf`) | External verification-command execution frozen as AT LEAST ONCE; the guarantees live on the durable boundary (exactly one bound result authoritative, applied to progress at most once, no skipped verification, idempotent convergence). Every contradictory exactly-once/no-duplicate provider-execution claim was removed or reworded across `verification_revision`, verification recovery reconstruction, the crash-safety and fault-injection suites, the first-correction ledger, the R0-R6 note, the master addendum, and the follow-up work log. The crash-after-execution-before-persist regression is renamed `test_at_least_once_execution_after_crash_before_result_save` and asserts two permitted provider attempts, one authoritative durable result, progress applied once, and no post-convergence re-execution. |
| C4 | complete (2026-08-28, `4385678`; crash-boundary evidence corrected in the follow-up commit) | All four mutable transaction journals (verification revision, R2 reconstruction, R3 reconciliation/recovery, R4 authority repair) replace phase documents through the shared `runtime_json.atomic_write_json` (fsync + `os.replace`, temp cleanup on ordinary exceptions); schemas and loaders unchanged. Direct primitive tests (`tests/test_runtime_json.py`) inject failures at `os.replace` itself: before the replacement the previous target bytes survive with no temp file left, and after the replacement the complete new JSON is exposed with no temp file left. Transaction-level injection patches `os.replace` filtered by the destination journal path (never `atomic_write_json`): collectively the four surfaces cover the initial-intent write (verification revision before-replacement — the journal never comes into existence; R3 after-replacement — `intent` exposed) and later phase advances (R2 after-replacement — `verification_persisted` exposed; R3 and R4 before-replacement — the prior valid `intent` phase survives with the temp file cleaned up; verification revision after-replacement — a later phase exposed). Replay from each surviving old/new phase converges without duplicate audit, progress, revision creation, or durable verification result application, with provider execution within the frozen at-least-once contract. |

Final gates (including the crash-boundary evidence correction): focused
atomic/runtime and transaction suites 47 passed; `uv run pytest -q` 2889
passed; `uv run ruff check .` clean; `uv run mypy src` 165 source files
clean; `git diff --check d361ee9..HEAD` clean; `git status --short` empty.
The at-least-once execution semantics are frozen above; no Task Pack
`replay_safe`/`manual_on_uncertain` policy was introduced.
