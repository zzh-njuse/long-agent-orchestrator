# Recovery Architecture Implementation Plan

Status: safe implementation phases complete; final audit recorded
Master record: `docs/tasks/recovery_architecture_master_implementation.md`

Every behavior phase records CURRENT, TARGET, CHANGE, INVARIANTS, and TEST
before code changes. Update the completion ledger after validation.

## Phase 0 — audit and normative documents

**CURRENT.** The runtime has mature but distributed string-keyed routing,
separate stage/repair/recovery/audit budgets, strict verification preflight,
human hard-stop and pending-input paths, and Operator Intervention epochs.
Uncommitted candidate work adds an immutable Unified Event model, a pure
detector, append-only ledger, read-only ControlContext, fail-open observation
hooks, and a non-authoritative shadow policy/comparator. Existing focused tests
for that candidate pass. Several candidate documents predate the frozen master
task and disagree on ambiguous-signal handling.

**TARGET.** One internally consistent normative architecture and an auditable
phase ledger, with all prior candidate work preserved for validation.

**CHANGE.** Reconcile the Failure Classification Map and Human Autonomy
Boundary; add the Recovery Policy Matrix, this implementation ledger, and the
master task record.

**INVARIANTS.** Documentation alone changes no lifecycle, retry, budget,
verification, audit, or human authority.

**TEST.** Cross-document registry checks, `git diff --check`, and inspection.

## Phase A — observation-only failure classification

**CURRENT.** `unified_event.py` already defines exactly seven classes and
frozen events. `unified_event_detection.py` is pure and side-effect free; hooks
run only after authoritative writes and are fail-open. Most high-confidence
mappings exist, but ambiguous `development_blocked` and `process_error` return
only deferrals instead of a conservative failure event. Status does not yet
have a stable read-only classification projection.

**TARGET.** Ambiguous failure signals produce `UNKNOWN_FAILURE` with explicit
ambiguity while retaining the original signal/deferral; high-confidence cases
remain deterministic. Classification is observable but cannot route or spend.

**CHANGE.** Add a standalone dependency-safe classifier and an explicit,
fail-soft status fact collector over current state, Verification Preflight,
Verification Result, and current Requirement State. Keep the pre-existing
untracked Unified Event detector as candidate work: it is not used as the Phase
A authority because its ambiguous-signal and budget-boundary semantics still
require later reconciliation.

**INVARIANTS.** Pure functions; no I/O or mutation in classification; no route,
budget, retry, or state-machine consumer; legacy persisted values remain valid.

**TEST.** `audit_protocol_failed`, preflight `command_policy`, clear control
invalid, completion/wait no-failure, ambiguous `development_blocked`, ambiguous
`process_error`, purity, conflict handling, artifact precedence/corruption,
byte-for-byte status read-only behavior, schema, hooks, ledger, and legacy load
tests. Focused status/classifier tests: 28 passed. Full `test_autonomous.py`: 42
passed. Architecture-sensitive suite: 572 passed. Full regression: 2651 passed.
`ruff check .`, `mypy src`, and `git diff --check` passed.

## Phase B — signal normalization

**CURRENT.** `development_blocked`, `process_error`, and `stop_unhandled` lose
producer meaning in legacy scalar fields. Retry-kind sets are duplicated across
the harness, stage runner, recovery, and policy surfaces with different
purposes.

**TARGET.** Additive typed provenance identifies producer domain and cause;
unknown legacy records still load and classify conservatively. Unhandled-stop
observability retains the actual signal. Only mechanically identical retry
registries share an authority.

**CHANGE.** Added frozen `FailureSignalProvenance` and
`UnhandledStopProvenance` records plus optional `AutonomousState` fields.
Trusted vNext writers now identify stage-attempt exhaustion, repair-planning
protocol invalidity, model-subprocess `process_error`, invocation exceptions,
and outcome-resolver exceptions. Invocation state separately persists the
runner's computed `failure_kind` and subtype, so `context_limit` is not lost
behind `terminal_reason=api_error`. The concrete unhandled-stop graph node
persists the original route facts before returning the same break directive.

Retry registries were audited but not broadly merged. The CLI verification
registry remains the existing identity alias of `SAME_STAGE_RETRY_RESULTS`.
The continuous-loop auto-development registry is intentionally a strict subset
that excludes verification timeout/setup/rejection, and terminated-attempt,
classic task-retry, transient API, and finalizer-eligibility sets retain their
separate authority meanings.

**INVARIANTS.** No free-text parsing as authority; no persisted-field rename;
no routing change; no new retry; no rewritten history.

**TEST.** Producer-domain cases, legacy JSON loading (including historical 4/3
stage-attempt evidence), round-trip persistence, `context_limit` durability with
zero transient retry, stop provenance, retry-set equality/non-equality, and
routing/recovery/commencement equivalence. Focused integration: 198 passed;
stage-attempt compatibility: 73 passed; full regression: 2694 passed.
`ruff check .`, `mypy src`, and `git diff --check` passed.

## Phase C — recovery policy layer

**CURRENT.** The legacy `autonomous_routing` function owned a complete and
working precedence table, while the uncommitted Unified Event / ControlContext /
shadow candidate was observation-only and could not represent all no-event
lifecycle branches. Promoting that candidate would also have duplicated budget
eligibility and crossed into later Phase D-H behavior.

**TARGET.** One typed, Controller-owned policy projection preserves the complete
legacy precedence and names only the six frozen semantic Recovery Routes. A
route projection must not itself grant an attempt; existing budget and validator
seams remain authoritative.

**CHANGE.** Added a narrow frozen `RecoveryPolicyContext` copied only from the
current `AutonomousState` and loop arguments, plus a frozen validated
`RecoveryPolicyDecision`. `recovery_policy.py` now holds the single routing
precedence implementation and `autonomous_routing.py` is a compatibility adapter
that returns `decision.next_action`. The existing `verification_failed`, two
finalizer same-stage results, `max_turns`, and `api_retry_exhausted` branches are
projected as `RETRY_CURRENT_EXECUTION`. Marker-only routing, `no_marker`, invalid
structured-finalizer output, and unhandled states retain their exact legacy
action with `LEGACY_COMPATIBILITY` and no invented semantic route. The broader
Unified Event / ControlContext / shadow / comparator candidate remains preserved
but uncommitted to this authority path.

**INVARIANTS.** No classifier, model output, event history, operator prose, or
caller-supplied route can select the next action. Event counts are not budgets.
The route owner field is descriptive ownership, not capacity. Stage-attempt,
recovery, audit, epoch, and global-resource guards are unchanged and continue to
validate eligibility at their existing seams. Old durable state yields the same
next action.

**TEST.** An independent frozen copy of the old precedence is compared across
1,152 state combinations and all seven next actions. Focused tests cover the
exact six-route registry, deterministic projections, ambiguous compatibility,
legacy loading, Phase B provenance non-interference, invalid decision shapes,
purity, immutability, no I/O, dependency isolation, and adapter compatibility.
Focused policy/routing/provenance: 50 passed; architecture-sensitive routing,
recovery, stage-attempt, checkpoint, and shadow-observation suite: 219 passed.
Full regression: 2716 passed. `ruff check .`, `mypy src` (147 source
files), and `git diff --check` passed.

## Phase D — bounded Verification Infrastructure recovery

**CURRENT.** Preflight blocks invalid commands and persists a failure, but a
matching preflight failure must be made authoritative over any older
`verification-result.json`. Untyped legacy `verification_timeout`,
`verification_setup_error`, and `verification_rejected` states retain their
existing routing; there is no explicit verification-only recovery budget.

**TARGET.** Only a mechanically typed transient launcher failure may enter
bounded verification-only retry. Untyped legacy timeout/setup/rejected states do
not gain automatic authority. A matching persisted preflight failure takes
precedence over any stale verification result, and repeated identical typed
failure facts for the same verifier fingerprint terminate as no progress. This
phase retries the existing verifier and does not add model-assisted repair.

**CHANGE.** Add a small persisted verification-recovery record with a fixed
maximum of two attempts. Reserve and persist each attempt before launching the
verification command so a crash cannot replay uncounted work. Re-run the
existing verifier only after the existing preflight passes; terminate in Failure
Escalation on preflight failure, an untrusted/unrepairable cause, no progress, or
budget exhaustion.

**INVARIANTS.** No command bypasses preflight, and a stale verification result
cannot override a matching preflight failure. No Requirement is rewritten and
no verifier/evidence is fabricated. Verification recovery neither consumes,
refunds, nor grants a Development attempt. Its two-attempt budget is cumulative,
is not renewed by Operator Intervention epochs, and does not reset global usage.

**TEST.** Typed transient-launcher success, legacy timeout/setup/rejected
compatibility, stale-result/preflight precedence, invalid-command non-execution,
reserve-before-run crash replay, the two-attempt bound, no-progress termination,
terminal escalation, Development counter identity, intervention-epoch
interaction, and full regression passed at the Phase D validation gate; the
subsequent Phase F full suite passed 2749 tests with this behavior intact.

## Phase E — Verification Failure diagnosis

**IMPLEMENTED.** Executed `failed` results now enter an append-only, strictly
validated diagnosis contract bound to task, PLAN revision, stage, Development
attempt, verification definition, and exact result occurrence. Diagnostic
evidence is bounded and excludes raw stdout/stderr.

**CONTROLLER MAPPING.** `PRODUCT_DEFECT` maps only to Development Repair;
`VERIFICATION_INFRASTRUCTURE` maps only to Verification Repair; unresolved
attribution receives at most two diagnosis occurrences and then becomes Failure
Escalation. The runtime records `UNRESOLVED` whenever no semantic diagnostician
is connected or the diagnostician fails closed; it never guesses attribution
from process output. Since 2026-08-25 (architecture follow-up item 2.3, commit
9ec0002) a trusted semantic diagnostician is connected: one bounded,
mechanically read-only (Read/Glob/Grep only) invocation answering a closed
attribution schema, fail-closed to `UNRESOLVED`; routing authority remains
exclusively with the Controller mapping.

**FILES.** `verification_failure_diagnosis.py` owns schema, persistence, fixed
budget, and mapping. `autonomous_plan_runtime.py` binds executed failures and
stops unresolved exhaustion as `development_blocked`, not a decision request.

**INVARIANTS.** A diagnosis has no route field. The model cannot route, change
Requirements, or establish product truth. Malformed history fails closed.
Unresolved diagnosis is a Failure Escalation, never a Human Decision.

**TEST.** Product/verifier/unresolved mappings, malformed artifacts, exact
evidence binding, raw-output exclusion, idempotency, and fixed-bound exhaustion.

## Phase F — human request normalization

**IMPLEMENTED.** `human_request_semantics.py` now projects `NONE`,
`FAILURE_ESCALATION`, `HUMAN_DECISION_REQUIRED`, or
`HUMAN_AUTHORIZATION_REQUIRED` without changing lifecycle state. It separately
identifies Stage Decision, PLAN Revision, Requirement Revision, and Human
Verification protocols and makes each timeout policy explicit.

**STAGE-DECISION AUDIT.** There is one production creation seam:
`STAGE_RESULT.json.human_request` → `create_pending_for_stage`. Its three prose
fields are schema-validated, but no Controller validator proves that question,
answers, and fallback preserve Requirements, acceptance, goal, scope, and
safety. The projection therefore marks it `UNPROVEN_LEGACY`; Phase G remains
gated and this phase changes no timeout behavior.

**AUTHORIZATION.** Requirement source drift now persists
`human-authorization-request.json` before the hard stop. It binds current and
proposed values by content digest/reference, the reason, requested change, and
affected authority surfaces. `deadline` and `fallback` are structurally null.
The artifact exposes no approve/apply method because arbitrary in-band
Requirement mutation cannot yet safely rebind PLAN, Snapshot, Audit, and
verification authority. (Since resolved by the D3 ruling's human-only
`autonomous-apply-requirements` seam; the proposal artifact itself still has
no approve/apply API — see "Remaining architecture gaps" item 1.)

**INVARIANTS.** `human_decision_required` still has no production writer and is
projected as a hard stop if encountered. Failure escalation, authorization,
PLAN Revision, Human Verification, and Operator Intervention remain distinct. A
proposal is not approval or mutation; Phase F adds no timeout semantics.

**TEST.** Projection matrix, stage-decision authority gate, persisted proposal
round-trip/idempotency/conflict, no-timeout shape, and real drift integration.

## Phase G — decision timeout normalization

**AUTHORITY-BOUNDARY BLOCKED.** `stage_decision` still defaults to 15 minutes and
persists its fallback before waiting. Its sole producer accepts model-authored
question/recommendation/fallback prose. Schema validation proves presence and
shape, but no Controller validator can mechanically prove that every offered
answer and fallback preserves Requirements, Acceptance Criteria, user goals,
scope, and safety constraints.

Changing 15 to the target approximate 30-minute default would therefore broaden
an unproven timeout authority. Phase G makes no runtime timeout change. The pure
`phase_g_timeout_eligible` guard records the required gate and returns false for
the current `UNPROVEN_LEGACY` projection. A future phase may proceed only after
a trusted authority-preservation validator or a narrower Controller-authored
decision schema exists.

**INVARIANTS PRESERVED.** Failure Escalation, Human Authorization, Human
Verification, and PLAN Revision remain no-timeout. Existing stage-decision
fallbacks remain predefined and are not invented after expiry.

**TEST.** The projection proves current stage decisions are ineligible for Phase
G normalization; existing default/config override, late-answer, restart, and
categorical no-timeout regressions remain unchanged.

## Phase H — human status and recovery UX

**IMPLEMENTED.** `human_recovery_status.py` composes the existing failure and
human-request projections into one frozen advisory view. Text and JSON status now
explain why execution stopped, Failure Class, Human Request Semantic/protocol,
allowed human actions, recommended action, relevant stage/audit/recovery/global
budgets, and recovery authority.

Actions are selected only from typed status/reason/protocol facts. Recovery
authority remains explicit: Controller-derived recovery, explicit human response,
explicit Human Authorization, Human Verification protocol, or none. The view
cannot select a Recovery Anchor or resolve any request.

Status loading of optional pending/authorization observability fails soft with a
named warning. PLAN-stage budget lookup also fails soft. These paths perform no
writes; malformed authoritative runtime state remains governed by its existing
strict loaders outside read-only status.

**INVARIANTS.** Recommendations are marked `advisory_only=true`; status grants no
lifecycle power, changes no counters, and cannot mutate evidence or authority.

**TEST.** Golden cases cover failure escalation, Decision, Authorization, PLAN
Revision, Human Verification, completion, budget display, corrupt optional
artifacts, and no-side-effect behavior. Validation: 82 focused, 283
architecture-sensitive, and 2757 full tests. `ruff check .`, `mypy src` (152
source files), and `git diff --check` passed.

## Completion ledger

| Phase | Completed work | Files / tests | Compatibility / remaining migration |
| --- | --- | --- | --- |
| 0 | Repository/docs/history audit completed; frozen documents reconciled and required records created. | Normative Markdown files; registry/section inspection; `git diff --check`. | Existing candidate code remains outside this docs phase until phase-specific validation. |
| A | Pure seven-class classifier and explicit read-only status projection completed. | `failure_classification.py`, CLI status collector/rendering, focused classifier/status tests; 28 focused, 572 architecture-sensitive, 2651 full tests; Ruff/mypy/diff checks pass. | Legacy absent metadata remains valid; ambiguous values are UNKNOWN. Candidate Unified Event detector remains outside this phase until its semantics are reconciled. |
| B | Additive producer/cause provenance, durable invocation cause, unhandled-stop raw facts, and retry-set semantic audit completed without changing authority. | `failure_provenance.py`, optional state fields, five trusted vNext producer families, invocation/graph integration; 198 focused and 2694 full tests; Ruff/mypy/diff checks pass. | Legacy records default to no provenance and remain conservative. Classic `TaskState` review/git/recovery `process_error` producers and ambiguous verification timeouts remain later migration seams. |
| C | Typed Controller recovery projection and compatibility adapter centralize the old precedence without changing behavior. | `recovery_policy.py`, adapter, and equivalence tests; 22 policy, 50 focused, 219 architecture-sensitive, and 2716 full tests; Ruff/mypy/diff checks pass. | Only proven same-stage/finalizer recovery branches expose `RETRY_CURRENT_EXECUTION`; ambiguous branches retain the old action with no route. Broad Unified Event/shadow candidate remains unstaged. |
| D | Fixed two-attempt Verification Infrastructure recovery implemented. | `verification_recovery.py`, runtime wiring, focused and full regression. | Only typed transient launcher failures qualify; legacy ambiguity gains no authority. |
| E | Exact-result-bound Verification Failure diagnosis implemented. | `verification_failure_diagnosis.py`, runtime wiring; 133 architecture-sensitive tests. | Trusted semantic diagnostician connected as architecture follow-up item 2.3 (commit 9ec0002, 2026-08-25): bounded, read-only, fail-closed; unresolved results escalate after two occurrences. |
| F | Human request semantics and no-timeout Requirement proposal implemented. | `human_request_semantics.py`, `human_authorization.py`; 201 architecture-sensitive and 2749 full tests. | Generic in-band Requirement apply/approval remains intentionally unavailable. |
| G | Authority gate implemented; timeout normalization blocked. | `phase_g_timeout_eligible`; 66 focused/architecture-sensitive tests. | Legacy stage-decision objective preservation is unproven, so the 15-minute default remains unchanged. |
| H | Complete advisory human recovery status implemented. | `human_recovery_status.py`, text/JSON CLI integration, golden/no-side-effect tests. | Recommendations remain non-authoritative; final validation recorded in the task report. |

## Known legacy ambiguity

- Legacy `development_blocked` still carries external-blocker and plan-revision
  meanings; new stage-attempt and repair-planning writers are distinguished.
- Legacy and classic `TaskState` `process_error` records still lack provenance;
  new vNext model/invocation/resolver writers are distinguished.
- timeout and verification failure/setup signals lack decisive attribution in
  legacy state.
- Historical `stop_unhandled` records lack raw facts; new stops preserve them.
- `stage_decision` currently lacks a universal typed proof that every answer is
  objective-preserving.

Until normalized, each ambiguous failure is `UNKNOWN_FAILURE` and must not gain
automatic recovery authority.

## Final repository-wide architecture review

The post-Phase-H audit repeated every search required by the master task over
production code and tests. It also distinguished the preserved, uncommitted
Unified Event / ControlContext / hook / shadow-policy candidate from tracked
runtime authority.

- **`failure_kind` comparisons.** Low-level runner/result code still compares
  concrete invocation failures to classify terminal process behavior and apply
  the independent transient API retry contract. PLAN-revision re-entry validates
  its exact legacy hard-stop tuple. These are not alternate Recovery Policy
  owners. Ambiguous classic `TaskState.process_error` remains unproven and is
  intentionally classified as `UNKNOWN_FAILURE`.
- **`last_stage_result` comparisons.** Semantic autonomous-loop routing is
  centralized in `recovery_policy.py`; the adapter contains no second table.
  Other comparisons remain at lifecycle boundaries (completion, PLAN revision,
  resume), in Development-attempt eligibility, and in compatibility validation.
  They continue to enforce budgets or artifact/state consistency rather than
  accepting model-selected routes.
- **`human_required_reason` comparisons and writes.** New hard stops use the
  centralized escalation helper with typed provenance. PLAN-revision re-entry
  reconstructs a previously authorized hard stop, while Operator Intervention
  and Audit recovery clear it only through their validated Controller paths.
  `human_decision_required` still has no production writer.
- **Stage Decision and timeout fallback.** The only ordinary Decision creation
  path remains `STAGE_RESULT.json.human_request` to `create_pending_for_stage`.
  Restored/default `stage_decision` assignments do not create new decisions.
  Only this legacy protocol has a persisted deadline/fallback; PLAN Revision,
  Human Authorization, Failure Escalation, and Human Verification do not. The
  default stays 15 minutes because objective preservation is not proven.
- **Retry sets.** The recovery-policy auto-loop set, Development-attempt
  eligibility set, transient API policy, classic task retry set, structured
  finalizer retries, and verification-only recovery budget remain distinct where
  their authority differs. The CLI verification set is still an identity alias
  of the authoritative Development eligibility set. Prompt-length/context-limit
  failures remain non-transient.
- **Verification routing.** Typed transient launcher failures use the dedicated
  two-attempt verification-recovery ledger. Executed failures use exact-result
  diagnosis and Controller mapping. Untyped legacy timeout/setup/rejection
  values retain conservative compatibility behavior; the old
  `verification_failed` same-stage route remains only where the existing
  Development-attempt contract authorizes it.
- **Budget resets.** Resets found by the audit apply only to new/replaced stages
  in an explicitly approved PLAN revision, fresh invocation-local counters, or
  retirement of a local recovery chain. Cumulative per-stage recovery history,
  logical-stage Development lifetime use, and global calls/tokens/cost/runtime
  are not reset. Operator Intervention snapshots baselines and opens only its
  existing bounded epoch windows.
- **Operator Intervention.** Recovery Anchors are still derived from durable
  Controller state. Guidance is delivery-only and cannot select an anchor,
  rewrite evidence, complete a task, create a Development budget, or decide
  product truth.

### Remaining architecture gaps

1. ~~Generic in-band Requirement Authorization has a durable proposal but no
   approve/apply API.~~ **Resolved** (architecture follow-up item 2.5, D3 ruling,
   commits e62fd9f/57dcc1d/28a3eb6/e96b71d): the proposal artifact still exposes
   no approve/apply API by design. The exit is a dedicated human-only command,
   `autonomous-apply-requirements`, runnable only under the Controller main lock
   in `HUMAN_REQUIRED(requirement_revision_required)`: the human supplies the
   complete new source set explicitly; the command freezes a new Requirement
   Revision, integrity-checks it, atomically flips `active.json`, writes an
   immutable apply record, and restores the pre-escalation routing state
   (proposal stays PENDING as historical evidence; history is never rewritten).
   PLAN is retained and re-reviewed by a fresh audit cycle — the rebinding is
   lazy at the next continuation's audit-cycle resolution, which bootstraps a
   new cycle with rebuilt all-pending Requirement State; old evidence remains
   historical in its old cycle directory. Each PLAN revision is stamped with the
   active Requirement Revision id as pure provenance, never a gate. Model
   participation is zero; there is no timeout semantics.
2. Legacy Stage Decision answer/fallback prose lacks a trusted validator proving
   preservation of Requirements, Acceptance Criteria, user goals, scope, and
   safety. Phase G therefore remains authority-boundary blocked.
3. Historical `development_blocked`, classic `process_error`, verification
   timeout/setup signals, and old `stop_unhandled` records remain partially
   ambiguous. Backward compatibility requires conservative classification until
   typed provenance exists.
4. Verification Failure diagnosis records `UNRESOLVED` when no semantic
   diagnostician is connected or the diagnostician fails closed. A constrained
   semantic diagnostician is connected (architecture follow-up item 2.3, commit
   9ec0002): bounded, mechanically read-only, closed-schema, fail-closed. The
   bounded Controller escalation is complete; diagnosis is evidence, never
   routing authority.
5. The Unified Event, event-ledger, ControlContext, hook, shadow-policy, and
   comparator candidate was evaluated after Phase H and then removed from the
   working tree (2026-08-24); only the Phase A-H authoritative artifacts
   remain. Earlier phase entries that call it "preserved uncommitted" record
   the historical state at the time of those phases. Any future event-ledger
   or shadow-policy integration must be rebuilt from the frozen classifier,
   policy, and budget boundaries, and must reconcile its projections with the
   authoritative `failure_classification.py` / `recovery_policy.py` seams.
6. The flat `AutonomousState` persistence shape (104 fields, no cross-field
   validation) was migrated to the v2 authoritative persistence format
   (architecture follow-up item 2.2, 2026-08-25, commits e4cae1e / 100fb00 /
   643e131 / da02531): semantic blocks, a closed discriminated lifecycle
   union, and a durable escalation-history block, validated at the single
   load/save gate by provably-safe hard invariants (a HUMAN_REQUIRED state
   must carry a structured reason; verification-recovery episode/flag and
   human-verification cycle/type pairs cannot be split). v1 archives and
   checkpoints load with zero migration; the in-memory model, routing table,
   and lifecycle loop are unchanged. Retirement of flat in-memory reads is
   governed by the follow-up plan's P3 policy (semantic clusters migrate on
   touch; mechanical telemetry stays flat).

No remaining gap grants automatic recovery, timeout, mutation, or truth-setting
authority. The implementation therefore satisfies Definition of Done case B:
all safe phases are complete, and remaining behavior changes require an explicit
authority-preservation design or continued backward-compatible normalization.
