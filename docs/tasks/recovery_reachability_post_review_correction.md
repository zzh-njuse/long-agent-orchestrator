# Recovery Reachability Post-Review Correction

Status: required fix-forward work
Baseline: `b2669c9`

The R0-R6 commits and their 2830-test gate are real, but the track is not
accepted. Independent review found contract-level gaps that the new tests do
not exercise. Fix all findings below without amend/reset/rebase and without
touching live R2 state or repository.

At bootstrap this file and
`docs/tasks/recovery_reachability_post_review_correction_goal.md` are the only
authorized untracked inputs. Include them in the first correction commit. Stop
if any other dirty path exists.

## F1 - Advertised actions are not actually admissible

`project_recovery_actions` uses state-only shallow gates while each command
adds PLAN/artifact/I/O validation. It therefore advertises actions the command
will reject. Confirmed reproduction: a
`HUMAN_REQUIRED(verification_infrastructure_unresolved)` state with no PLAN
advertises `revise-verification-definition`, while
`verification_revision_eligibility` rejects it because PLAN.json is absent.
`reconcile-plan-state`, `recover-plan`, and generic Operator Intervention
have analogous false advertisements.

The representative-state test only calls the projection; it does not call the
command/service validator and is self-confirming.

Fix:

- Define one full, read-only eligibility interface with repository/task
  context and artifact checks. Both status and command entry points must call
  that exact validator.
- If a state-only projection remains, label it as a candidate/hint, never
  `admissible`.
- Status must not advertise an executable action that deep validation rejects.
- Include Operator Intervention anchor validation and distinguish recover-plan
  from reconcile-plan-state by actual PLAN health.
- Add negative fixtures for missing/corrupt PLAN, missing evidence, invalid
  recovery ledger, invalid pending artifacts, and mismatched provenance.
- Tests must call the real shared validator/command service, not duplicate its
  expected state predicates.

## F2 - Verification revision can lose verification across a crash

In `verification_revision.py`, the apply record and resulting PLAN are written,
the escalation boundary is cleared, and state is saved before verification
runs. If the process dies after that state save but before
`run_verification_commands`, replay enters `_already_converged_replay` merely
because state left HUMAN_REQUIRED and PLAN advanced. It returns success without
a verification result and never runs verification.

Fix:

- Make the apply transaction phase-explicit and replayable: prepared,
  plan-applied, verification-pending/running, result-persisted,
  progress-applied, converged (exact names may differ).
- An apply record plus advanced PLAN is not convergence proof.
- If verification is required and no result bound to the proposal/stage/command
  digest exists, replay must resume the pending verification so exactly one
  durable result becomes bound.
- If a result exists but progress is absent, replay must idempotently apply
  progress without rerunning verification.
- Do not clear the only recovery boundary before a durable continuation marker
  exists.
- Add injected-crash tests after every durable write and before/after command
  execution. Assert no skipped verification and no duplicated durable result
  application.

## F3 - PLAN recovery bypasses admission and bounded-history rules

`recover_plan._validate_candidate` checks only schema and task ID. A human
candidate or snapshot containing forbidden verification commands can become the
authoritative PLAN without canonical preflight, recreating the original R2
failure. A candidate may also reset attempts/completed history because no
historical-prefix or ledger constraint is enforced.

Fix:

- Every PLAN source that can become authoritative through recover-plan,
  including runtime snapshot, immutable prior revision, and human candidate,
  must pass the canonical no-execution verification-definition admission.
- Validate Requirement provenance and all existing PLAN invariants.
- A candidate must preserve every mechanically provable completed stage,
  attempt lower bound, completion record, budget/history fact, and immutable
  prefix. Any requested semantic replacement beyond those facts requires a
  separately bound explicit human proposal; `--approve` plus an arbitrary
  file is insufficient.
- Preserve the damaged PLAN bytes or absence fact before replacement.
- Add forbidden-command and history-reset candidate tests.

## F4 - Recovery transactions mutate before conflict/audit completion

The implementation repeatedly claims audit-before-authority, but several paths
write authority first:

- `recover_plan` writes PLAN and state, then writes its record.
- `reconcile_plan_state` may write a restored PLAN or raised attempts before
  later discovering contradictions and returning `choice_required`.
- verification recovery reconstruction performs state, ledger, verification,
  and PLAN progress mutations before its immutable repair record.
- Requirement authority repair activates a revision and may mutate state before
  its repair record.

This violates ambiguity fail-closed and leaves unaudited partial states on
crash.

Fix:

- Diagnose and collect all contradictions before any authoritative mutation.
- Persist a deterministic, immutable intent/transaction record before mutation.
- Use phase markers and idempotent convergence for every multi-artifact repair.
- Never return `choice_required` after changing PLAN/state/authority.
- A timestamp-only record ID is not a replay identity. Bind transaction IDs to
  task, cause, source hashes/revisions, target and explicit human decision.
- Add fault-injection tests at each write boundary for R2, R3, and R4.
- Repeated invocation must converge without duplicating any durable
  verification result, history, usage, attempts, revisions, or audit records.

## F5 - Producer inventory conformance is too weak

The source scan checks only whether a module containing any
`.status = "blocked"` assignment appears somewhere in the handwritten
inventory. A new unregistered blocked branch inside an already-listed module
passes. Coverage of every reason value also does not prove coverage of every
producer.

Fix:

- Give terminal writes stable producer IDs through a centralized helper or an
  AST-checkable declaration at each write.
- Compare the discovered producer IDs, not module names, exactly against the
  inventory.
- Add a mutation-style test fixture proving that a second unregistered writer
  in an already-inventoried module fails conformance.
- Keep explicit exclusions narrow and mechanically justified.

## Required validation

Add regression tests that fail on baseline `b2669c9` for every finding before
or alongside its fix. Run focused suites, then in order:

1. `uv run pytest -q`
2. `uv run ruff check .`
3. `uv run mypy src`
4. `git diff --check b2669c9..HEAD`
5. `git status --short`

Update the R0-R6 ledger and architecture logs to say the original completion
report was corrected. Do not claim completion from green legacy tests. Report
new/fix-forward hashes, exact counts, crash points covered, the shared deep
eligibility evidence, PLAN admission evidence, producer-ID coverage, and clean
status.

## Ledger

| Finding | State | Evidence |
| --- | --- | --- |
| F1 | complete (2026-08-28, `c3719ea`) | `recovery_action_eligibility.py` (703 lines): one read-only deep validator with repository/task/artifact context (PLAN health, evidence files, recovery ledger, pending artifacts, provenance), consumed by `project_recovery_actions` (status/text/JSON) and every command entry point via `recovery_action_eligibility`. The state-only shape is labeled a candidate, never `admissible`. Negative fixtures: missing/corrupt PLAN, missing evidence, invalid ledger/pending artifacts, mismatched provenance (`tests/test_recovery_action_eligibility.py`, 780 lines; fault-lab and provenance suites now call the real validator). |
| F2 | complete (2026-08-28, `c4e840a`; phrasing aligned to the at-least-once freeze by the second correction) | `verification_revision.py` apply is a phase-explicit replayable transaction (prepared → plan-applied → verification-pending/running → result-persisted → progress-applied → converged). An apply record plus advanced PLAN is not convergence; replay resumes pending verification so exactly one durable result becomes bound and applies progress idempotently without rerunning. The recovery boundary is cleared only after a durable continuation marker. Crash-injection after every durable write (`tests/test_verification_revision_crash_safety.py`): no skipped verification, no duplicated durable result application. |
| F3 | complete (2026-08-28, `350de02`) | Every recover-plan source (runtime snapshot, immutable prior revision, human candidate) passes canonical no-execution verification-definition admission; Requirement provenance and PLAN invariants validated; provable completed stages, attempt lower bounds, completion records, budget/history facts preserved (semantic replacement requires a separately bound explicit human proposal); damaged PLAN bytes/absence preserved. Forbidden-command and history-reset candidate tests (`tests/test_plan_recovery_admission.py`, 527 lines). |
| F4 | complete (2026-08-28, `d7bf0b5`; phrasing aligned to the at-least-once freeze by the second correction) | All contradictions diagnosed before any authoritative mutation; deterministic content-addressed intent records (task/cause/source-hashes/target/decision — never wall clock) precede the first authority write; mutable phase journals advance at each durable write boundary; crash-resume converges onto the same transaction identity. R2: ledger/verification/progress phases with evidence-based reclassification (no duplicated durable verification results). R3: recover-plan crash doors + reconcile resume (a stranded routing shape converges instead of no-op-stranding). R4: healthy-authority resume door; new-revision intent binds the exact human source-set digest before the freeze and reuses an already-frozen matching revision. No `choice_required` after mutation anywhere. Fault injection at each write boundary (`tests/test_repair_transaction_fault_injection.py`). |
| F5 | complete (2026-08-28, `6541725`) | `terminal_producer.declare_terminal_producer` declares a stable producer ID immediately before every blocked macro-state write (16 sites). The conformance test discovers declarations by AST per write site and compares the discovered IDs exactly, bidirectionally, against the inventory's 16 blocked producers; the single exclusion (`autonomous_plan`'s PLAN-internal stage mark) is explicit and justified. Mutation test injects both failure shapes (undeclared second writer; declared-but-unregistered ID) into a copy of an inventoried module and both fail. |

Final gates after F5: `uv run pytest -q` 2874 passed; `uv run ruff check .`
clean; `uv run mypy src` 165 files clean; `git diff --check b2669c9..HEAD`
clean; `git status --short` empty. The R0–R6 ledger and architecture logs
record that the original completion report was corrected.
