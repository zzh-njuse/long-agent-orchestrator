# Recovery Reachability R0-R6 Implementation Plan

Status: planned
Date: 2026-08-28

## 1. Objective

Close the gap between failure classification and executable recovery. Every
Controller-produced `blocked` or `human_required` state must either expose a
real, admissible action that changes the root-cause-bearing authoritative
artifact, or explicitly declare an external change, irreversible human choice,
or intentionally terminal disposition.

The motivating case is a persisted PLAN whose `verification_commands` fail
command-policy preflight. Nothing launches and the task escalates as
`verification_infrastructure_unresolved`, but neither Operator Intervention nor
the exhausted-stage-only PLAN revision can repair the authoritative definition.
This plan fixes that case and analogous control-plane hard stops.

A `FailureClass`, `RecoveryRoute`, or status recommendation is not implemented
recovery unless a Controller entry point, eligibility validator, root-cause
mutation, and tests exist.

## 2. Authority and required reading

Read completely before editing: `AGENTS.md`,
`docs/tasks/recovery_architecture_master_implementation.md`,
`docs/recovery-architecture-implementation-plan.md`,
`docs/autonomous_lifecycle.md`, `docs/tasks/architecture_followup_plan.md`,
and the production modules for failure classification, recovery policy, human
recovery status, PLAN runtime/revision, operator intervention, verification
preflight/recovery, and Requirement source authority.

Requirements, Acceptance Criteria, completed history, verification truth,
Audit/human authority, budgets, attempts, usage, replay identity, and immutable
evidence remain authoritative.

## 3. Frozen decisions

Keep the frozen seven-class vocabulary. Add typed cause/provenance, not another
top-level taxonomy. Derive recovery from exact producer and cause, not only a
broad reason or class.

Introduce one Controller-owned recovery-action registry or equivalent single
projection containing: stable action ID; typed eligibility; root authoritative
artifact; executable/external/human/terminal disposition; rejection reason;
postcondition; replay identity; and audit artifact. Status advertises an action
only when the same validator used by the command accepts the durable state.

Models may diagnose and propose bounded candidates but may not write PLAN,
state, Requirement authority, verification truth, budgets, or evidence.
Operator Intervention remains non-authoritative. Repairs are validated
proposal/application or mechanically proved reconstruction. Ambiguity fails
closed. Persist a backup/audit record and avoid partial authority writes.

The existing verification preflight is the single command-policy authority.
Reuse it in admission-only mode; do not execute commands or record results.

Never inspect, mutate, resume, or intervene in the live R2 repository or state:
`/home/agent/projects/delta-loot-simulator-vnext-e2e-r2` and
`/home/agent/.local/state/long-agent-orchestrator`. Use fixtures only. Legacy
states keep loading; migrations are additive and fail closed.

At bootstrap, these two untracked files are authorized task inputs and must be
included in the R0 checkpoint commit:
`docs/tasks/recovery_reachability_r0_r6_implementation_plan.md` and
`docs/tasks/recovery_reachability_r0_r6_goal_condition.md`. If any other dirty
or untracked path exists before implementation, stop and report it.

## 4. Checkpoints

### R0 - Producer inventory and executable contract

Inventory every production write of `blocked` and escalation to
`human_required`: status/reason/failure/result, typed cause, root artifact,
recommendation, actual entry and eligibility, whether it changes the root cause,
and target disposition.

Add the action contract and pure eligibility projection. Initially describe
working actions and mark new ones unavailable; never advertise unavailable
actions. Preserve lifecycle routing. Add a conformance test failing when a
terminal producer lacks an executable, external-repair, human-choice, or
intentionally-terminal disposition.

Commit: `docs: inventory terminal recovery reachability`

### R1 - Verification-definition admission and repair

Persist a cause such as `verification_definition_invalid` with preflight
category, command index, reason, stage, PLAN revision and evidence ref. Preserve
`VERIFICATION_INFRASTRUCTURE` broadly if compatibility requires it.

Reuse canonical no-execution preflight at initial PLAN acceptance, revision
proposal screening, approved revision application, and every path making
`verification_commands` authoritative.

Add `autonomous-revise-verification` or equivalent. It must require durable
definition-failure evidence; bind task/stage/revision/evidence; permit only the
current stage's verification commands and explicitly justified verification
acceptance text; reject scope/dependency/history/budget/attempt/result/unrelated
changes; preflight before review and application; require explicit approval;
increment PLAN revision without resetting history; clear only the obsolete
boundary; resume at verification, never Development; and be replay-safe/audited.

Fixtures cover pipe, `&&`, negation, redirection, and unknown executable.
Prove zero launch before repair and one legal verification after approval.

Commit: `feat: add verification definition admission and repair`

### R2 - Verification recovery-state reconstruction

Add `autonomous-repair-verification-recovery` or equivalent for
`verification_recovery_state_invalid`. Mechanically handle: preflight failure
with no launch; trusted terminal result not applied; launched attempt without a
terminal result and safe rerun; stale/orphaned episode; terminal replay already
applied; and contradictory evidence requiring structured human choice.

Use only durable PLAN, preflight/result artifacts, attempt/replay ledgers and
episode data. Never invent success, usage, approval, session, or truth. Repeated
repair is idempotent.

Commit: `feat: add verification recovery state reconstruction`

### R3 - PLAN recovery, reconciliation and graph diagnosis

Add separate operations:

1. `autonomous-reconcile-plan-state` for valid PLAN/state mirrors that
   disagree, deriving authority field-by-field from revision history, terminal
   results, attempt/replay ledgers and invocation checkpoints.
2. `autonomous-recover-plan` for missing/unparsable/schema-invalid PLAN,
   preferring a validated snapshot or prior immutable revision, otherwise a
   bounded human-approved recovery candidate.
3. Blocked-graph diagnosis for valid incomplete PLANs with no ready stage:
   dependency cycle, blocked dependency, missing completion application,
   exhausted stage, inconsistent stage status, or genuinely unsatisfiable.

Route to graph revision, dependency action, reconciliation, exhausted-stage
revision, Requirement revision, or explicit human choice. Test field-level
authority. Conflicting credible histories require structured human choice.

Commit: `feat: add plan recovery and state reconciliation`

### R4 - Requirement authority repair

Keep ordinary drift on the existing requirement-revision path. Add an explicit
path for `blocked(requirement_revision_invalid)` supporting: rebuild of the
active pointer from a human-selected validated frozen revision; explicit
rollback to a validated prior revision; complete new frozen revision when none
survives; and PLAN compatibility checking after changes.

Never infer Requirement truth from product code, model prose, PLAN, or partial
manifest. Preserve damaged authority as evidence.

Commit: `feat: add requirement authority repair`

### R5 - Provenance-aware development blocking and status

Audit every `development_blocked` producer. Only a producer proving a current
`in_progress` stage with exactly exhausted lifetime attempts may advertise or
enter exhausted-stage PLAN revision.

Give other producers specific causes/routes, including verification diagnosis
protocol/history invalid, completion-audit repair-planner invalid, missing stage
identity, and task/Requirement conflict.

Make status consume the same eligibility projection as CLI. Text/JSON show
producer/cause, broad class, root artifact, admissible actions, ineligibility
reasons, and executable/external/human/terminal disposition. Test every
advertised command against its representative state.

Commit: `refactor: make recovery actions provenance aware`

### R6 - Reachability fault lab and final audit

Add deterministic fixtures for: invalid verification command; invalid
verification recovery state; missing/corrupt/schema-invalid PLAN; PLAN/state
revision, stage and progress mismatch; valid blocked graph; corrupt Requirement
pointer/revision; and non-exhaustion `development_blocked`.

Each proves fail-closed behavior, correct cause/action, root-artifact repair or
declared boundary, idempotency, invariant preservation, correct resume point,
and no model-owned mutation/truth. Regress fresh audit, Requirement drift,
repair-limit intervention, environment repair, typed decision, and
exhausted-stage revision.

Update architecture documents factually and distinguish implemented, validated,
designed, and planned.

Commit: `test: enforce terminal recovery reachability`

## 5. Validation

For every checkpoint run focused and affected architecture tests, then:

1. `uv run pytest -q`
2. `uv run ruff check .`
3. `uv run mypy src`
4. `git diff --check`
5. inspect status and diff;
6. update this ledger factually and commit.

Fix forward only. Never amend, reset, rebase, or discard unrelated work.

## 6. Forbidden shortcuts

- Labels, route names, advice, and docs alone are not implementation.
- No arbitrary state/PLAN/Requirement/evidence/budget editing.
- Do not clear failures merely to resume or reset attempts, usage, budgets,
  completed history, or audit history.
- Do not rerun Development for verification-only repair.
- Do not duplicate verification policy or universally enable PLAN revision.
- Do not turn corrupted authority into ordinary drift.
- Do not weaken fail-closed behavior, schemas, import guards, or tests.
- Do not touch live R2/external state/network/other repositories.
- Do not use this runtime on its own repository.

## 7. Completion authority

Complete only when all seven fixtures have tested recovery or explicit
non-executable disposition, every advertised action is admissible, no terminal
producer is unregistered, all checkpoint commits/gates pass, and status is clean.
Report hashes, exact counts, inventory result, commands/authority boundaries,
migrations, invariants, remaining external/terminal cases, changed files by
checkpoint, and final `git status --short`.

## 8. Ledger

| Checkpoint | State | Evidence |
| --- | --- | --- |
| R0 | complete (2026-08-28) | `recovery_action_registry.py`: 11 action contracts (6 existing executable, 5 registered-unavailable for R1-R4), frozen 28-row terminal-producer inventory covering every blocked macro-state writer module (source-scan conformance test) and all 8 human_required reasons, plus the pure `project_recovery_actions` eligibility projection that never advertises unavailable actions. `tests/test_recovery_action_registry.py`: 10 tests. Non-executable dispositions registered as explicit external (environment/protocol-artifact repair) or terminal (`human_decision_required`). Full gates green. |
| R1 | complete (2026-08-28) | `verification_definition_admission.py`: canonical no-execution admission reused at stage commencement (before the attempt commits), bootstrap acceptance, revision screening, approved-revision application, and repair-plan intent; typed `verification-definition-failure.json` cause record (category/index/reason/stage/revision/evidence); escalation reuses `verification_infrastructure_unresolved` (classification stays `VERIFICATION_INFRASTRUCTURE`). `verification_revision.py` + CLI `autonomous-revise-verification`: two-phase human-approved bounded repair (immutable VREV proposal/apply records, single-field PLAN revision preserving all runtime history, obsolete-boundary clear, replay-safe convergence, resume at verification — never Development; admission evidence restores next-development routing). Fixtures: pipe/&&/redirection/blank (preflight), unknown executable (transient→recovery unrepairable), execution-time legacy preflight failure; zero launch before repair, one legal verification after approval. Registry action `revise-verification-definition` now available. Tests: 6 admission + 5 revision. |
| R2 | complete (2026-08-28) | `verification_recovery_reconstruction.py` + CLI `autonomous-repair-verification-recovery`: pure six-case diagnosis from durable PLAN/preflight/result/attempt/replay/episode evidence — preflight-failure-no-launch (pointer released, re-escalated to `verification_infrastructure_unresolved` so the R1 action owns repair), trusted-terminal-result-not-applied (ledger record where mechanically recordable + PLAN progress from the persisted STAGE_RESULT, never Development), launched-attempt safe rerun (bounded budget; interrupted reservations still count), stale/orphaned episode (pointer release + exactly one legal verifier execution + progress), terminal replay already applied (pointer release + routing restore), contradictory evidence (structured `verification-recovery-choice-request.json`, hard stop kept). Immutable `VRREP-` repair records; repeated repair idempotent (converged state reports replay). Registry action `repair-verification-recovery-state` now available. Tests: 7 (one per case + gate rejection + R1 chain). |
| R3 | complete (2026-08-28) | `plan_recovery.py` + CLI `autonomous-reconcile-plan-state` / `autonomous-recover-plan`. Reconciliation derives field-level authority from the immutable plan-revision history (a regressed on-disk PLAN is restored from the newest approved revision), the PLAN (progress mirrors, current-stage pointer, routing facts), and the attempt/replay ledger (attempt lower bounds, never decremented); conflicting credible histories fail closed to a structured `plan-recovery-choice-request.json`. Recovery prefers the validated runtime snapshot, then the newest validated immutable prior revision (revision audit or repair application intent), then a bounded `--approve`-gated human candidate; with no source, a structured human choice is required. Blocked-graph diagnosis classifies valid incomplete no-ready-stage plans (dependency cycles are schema-unrepresentable) into: state-pointer disagreement (mirror reconciled), inconsistent blocked mark with remaining budget (restored pending), missing completion application (applied through `apply_plan_progress`), exhausted dependency (`HUMAN_REQUIRED(development_blocked)` → existing exhausted-stage revision), or genuinely unsatisfiable (structured human choice). Immutable `plan-recovery-history` records. Registry actions `reconcile-plan-state` and `recover-plan` now available. Tests: 11 (health classification, snapshot/history/candidate/choice recovery, mirror-vs-history reconciliation, one per graph cause). |
| R4 | complete (2026-08-28) | `requirement_authority_repair.py` + CLI `autonomous-repair-requirement-authority` for `blocked(requirement_revision_invalid)`: damage diagnosis (pointer missing / pointer invalid / revision broken / healthy) with integrity-validated frozen candidates; pointer rebuild or explicit rollback via `--revision` (activation re-runs the full integrity check); complete new frozen revision from an explicitly supplied human source set (`--requirement-file`/`--requirement-reference`, `--approve`-gated) when nothing survives; damaged pointer bytes preserved as evidence in `requirement-authority-repair-history/`; post-change compatibility facts (PLAN provenance stamp is informational, source-authority guard decides routing). Ordinary drift stays on the existing requirement-revision path. Registry action `repair-requirement-authority` now available; the R0 registry staging guard updated to assert full availability. Tests: 5. |
| R5 | complete (2026-08-28) | Provenance-aware `development_blocked` routing and status. The registry's `revise-plan-exhausted-stage` gate now requires typed provenance proving the current stage's exactly-exhausted lifetime attempts (producer `stage_attempt_budget:stage_attempt_exhausted`, or any provenance whose `attempts_used == max_attempts` on the current stage); legacy escalations without provenance are not advertised (fail closed; the command's deep validator still proves the boundary from PLAN on entry). Cause-specific guidance for the other three producers: `diagnosis_exhausted` (inspect diagnosis history; revision only when the budget is also exhausted), `diagnosis_history_invalid` (external evidence repair), `repair_planning_protocol_invalid` (bounded intervention window). `human_recovery_status` now consumes the exact `project_recovery_actions` projection the commands use; text/JSON render admissible actions with disposition/entry point/root artifact plus per-action ineligibility reasons; `verification_recovery_state_invalid` guidance names the R2 reconstruction. Tests: 6 provenance-routing/representative-state + updated registry/status/CLI goldens. |
| R6 | complete (2026-08-28) | `tests/test_recovery_reachability_fault_lab.py`: seven deterministic fixtures (invalid verification command; invalid verification recovery state; missing/corrupt/schema-invalid PLAN; PLAN/state revision-stage-progress mismatch; valid blocked graph; corrupt Requirement pointer; non-exhaustion development_blocked), each proving fail-closed behavior, correct cause/action via the shared projection, root-artifact repair or declared boundary, idempotency, invariant preservation (attempts/history/ledger/budgets untouched; zero model calls), and the correct resume point; plus the six named regression paths (fresh audit, Requirement drift, repair-limit intervention, environment repair stays external, typed decision, exhausted-stage revision) against the same projection. Architecture documents updated factually: master-ledger addendum with the implemented/validated/designed/planned distinction and the follow-up-plan work log. Final gates: 2830 passed, Ruff clean, mypy 163 source files clean, `git diff --check` clean. |

**Correction (2026-08-28, post-review).** The R0–R6 completion above was
reviewed against baseline `b2669c9` and found overstated on five
contract-level gaps; the original completion report was corrected — see
`docs/tasks/recovery_reachability_post_review_correction.md` and its ledger.
Fix-forward hashes: F1 `c3719ea`, F2 `c4e840a`, F3 `350de02`, F4 `d7bf0b5`,
F5 `6541725`. In particular: R0's module-name conformance scan is superseded
by per-write-site producer-ID declarations (F5); R1's revision apply is
crash-safe and phase-explicit (F2); R2/R3/R4 repairs are intent-first,
journal-phased, and idempotently crash-convergent (F4, with no
  duplicated durable verification results — external command execution is at
  least once); status and every
command share one deep artifact-aware eligibility validator (F1); every
authoritative PLAN recovery source passes canonical admission and preserves
provable history (F3). Post-correction gates: 2874 passed, Ruff clean,
mypy 165 source files clean, `git diff --check b2669c9..HEAD` clean.

A second post-review correction (baseline `d361ee9`,
`docs/tasks/recovery_reachability_second_post_review_correction.md`) later
tightened the same surfaces: one request-aware PLAN-recovery admission
service shared by status/CLI/`recover_plan` (C1 `63a9613`), fail-closed
handling of an invalid recovery ledger (C2 `7198fc4`), the frozen
at-least-once external verification-execution semantics (C3 `de9d1bf`),
and atomic (`atomic_write_json`) transaction journals (C4 `4385678`).
Final gates after the second correction: 2887 passed, Ruff clean, mypy
165 source files clean, `git diff --check d361ee9..HEAD` clean.

### R0 producer inventory summary

Machine-checkable source of truth: `TERMINAL_PRODUCER_INVENTORY` in
`src/long_agent_orchestrator/recovery_action_registry.py` (28 rows). The
conformance test scans production modules for `blocked` macro-state
writers and fails when a writing module has no inventory row.

- blocked / PLAN authority (5 rows): `plan_blocked` and `plan_invalid`
  from plan runtime, `plan_invalid` (x2) plus invalid completion result
  from completion audit -> `recover-plan` (R3, unavailable) /
  `operator-intervene`; `plan_incomplete` -> `reconcile-plan-state`
  (R3, unavailable).
- blocked / Requirement authority (2 rows):
  `requirement_revision_invalid` from source authority and the vNext
  completion barrier -> `repair-requirement-authority` (R4,
  unavailable).
- blocked / process & environment (3 rows): process_error with
  invocation_exception provenance, recovery failure_kind, generic
  stage failure kinds -> explicit external repair of the named
  environment/root artifact.
- blocked / human-input protocol corruption (4 rows): corrupted
  waiting input (CLI + graph handler) and requirement-verification
  waiting failures -> explicit external repair of the named protocol
  artifacts.
- blocked / PLAN-revision protocol (2 rows): invalid revision
  request and invalid revision resolution -> explicit external repair
  (request/resolution artifacts preserved as evidence).
- human_required / 8 reasons: `repair_limit_reached` ->
  `operator-intervene` (bounded audit-repair epoch);
  `audit_protocol_failed` -> `operator-intervene` + `fresh-audit`;
  `verification_environment_unavailable` -> explicit external
  environment repair; `verification_infrastructure_unresolved` ->
  `revise-verification-definition` (R1, unavailable — the motivating
  gap); `verification_recovery_state_invalid` ->
  `repair-verification-recovery-state` (R2, unavailable);
  `requirement_revision_required` -> `apply-requirements` (existing);
  `human_decision_required` -> intentionally terminal (no production
  writer); `development_blocked` (4 typed producers) ->
  `revise-plan-exhausted-stage` / `operator-intervene` per provenance
  (R5 tightens routing to exact producer cause).
