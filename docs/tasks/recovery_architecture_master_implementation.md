# Recovery Architecture Master Implementation

Status: safe implementation phases complete; authority-boundary gaps recorded
Baseline: `03dc08feb88b712a09c08132336ccab170fba3f0`
Branch: `refactor/vnext-architecture-compliance-qwen38`

## Purpose

This record is the durable source of truth for the repository-wide Failure,
Recovery, and Human Autonomy architecture implementation. The work starts from
the preflight-before-execution baseline, incorporates the existing uncommitted
architecture work, and proceeds through independently validated phases. It is
not permission to operate on any live task.

## Frozen decisions

- Failure and Decision are different semantics. A failure means the current
  objective cannot be completed; a decision means execution can continue but
  needs a human choice.
- The Failure Class registry contains exactly:
  `PRODUCT_DEFECT`, `VERIFICATION_INFRASTRUCTURE`,
  `VERIFICATION_FAILURE`, `ENVIRONMENT_FAILURE`,
  `AUDIT_PROTOCOL_FAILURE`, `CONTROL_PLANE_FAILURE`, and
  `UNKNOWN_FAILURE`.
- The Recovery Route registry contains exactly: Retry Current Execution,
  Verification Repair, Development Repair, Audit Recovery, PLAN Revision, and
  Human Resolution.
- Classification is descriptive input. The Controller owns accounting and
  routing; validators own admissibility; models may diagnose or propose but do
  not acquire lifecycle authority.
- Failure Escalation, Human Decision Required, Human Authorization Required,
  Human Verification, PLAN Revision, and Operator Intervention retain distinct
  authority and timeout semantics.
- Existing Requirements, Acceptance Criteria, user goals, scope, safety
  constraints, Audit authority, Human Verification authority, evidence, and
  historical counters remain authoritative.
- A logical-stage incarnation has a hard lifetime Development-attempt budget.
  Ordinary resume, recovery, finalizer retry, and Operator Intervention cannot
  replenish it. Additional Development authority requires an explicitly human-
  approved PLAN Revision that creates a replacement stage with a new local
  budget while preserving the prior stage and its history.
- Operator Intervention may open only the bounded epoch windows its existing
  contract defines: recovery/finalizer, Audit protocol correction, and Audit
  repair. It cannot open a Development-attempt epoch or choose truth.
- Global model calls, tokens, cost, and runtime remain cumulative across every
  resume, recovery, PLAN Revision, fresh Audit Cycle, and intervention.
- Verification preflight remains the single mechanical validation gate before
  command execution. No second verification-definition parser may be added.

## Forbidden changes

- Never mutate `/home/agent/.local/state/long-agent-orchestrator` or
  `/home/agent/projects/delta-loot-simulator-vnext-e2e-r2` and never resume or
  intervene in the real R2 task.
- Never reset or clean the repository, discard existing work, fabricate
  evidence, rewrite history/counters, or silently grant attempts.
- Never let classification, model prose, a timeout, or Operator Intervention
  change Requirements, Acceptance Criteria, product scope, user goals, safety
  boundaries, or product truth.
- Operator/model text cannot select or override a Recovery Anchor. The
  Controller may derive and record one only from authoritative durable state.
- Never reclassify a context-limit/prompt-length failure as transient merely to
  obtain retries.

## Implementation phases

| Phase | Objective | Gate |
| --- | --- | --- |
| 0 | Audit current code, documents, history, and uncommitted candidate work; publish normative map, policy matrix, human boundary, and implementation plan. | Documentation consistency and diff inspection. |
| A | Add a pure seven-class classifier and expose it only through read-only observation/status surfaces. | Pure-function cases, legacy compatibility, architecture-sensitive regressions. |
| B | Add durable typed provenance for overloaded signals and normalize only mechanically equivalent retry registries. | Legacy states load; routing is unchanged; full regression. |
| C | Introduce a typed Controller-owned Recovery Policy projection and migrate only equivalent branches first. | Old durable state maps to the same next action. |
| D | Add bounded Verification Infrastructure recovery without creating Development authority. | Dedicated budget/no-progress/escalation tests and full regression. |
| E | Add structured Verification Failure diagnosis whose output is validated and mapped by the Controller. | Product/verifier/ambiguous cases and no model routing authority. |
| F | Normalize human request semantics and add a persisted authorization proposal seam where safely supported. | Timeout categories and authority surfaces are mechanically separated. |
| G | Normalize timeout-able Human Decision handling only after Phase F proves objective preservation. | Pre-recorded fallback; no timeout for every hard-stop category. |
| H | Expose failure, request, budget, recommended action, and recovery authority in read-only status UX. | Advice cannot grant actions; status regressions. |

## Validation gates

For every behavior-affecting phase:

1. run focused tests for the changed surfaces;
2. run architecture-sensitive recovery, verification, audit, human-boundary,
   budget, history, and legacy-state tests;
3. inspect `git diff` and run `git diff --check`;
4. run full `uv run pytest -q`, `uv run ruff check .`, and
   `uv run mypy src`;
5. commit only a coherent phase whose required validation passes.

A known pre-existing tool/type-check debt must be reported rather than hidden.
It may not be "fixed" by weakening checks.

## Completion criteria

- Normative documents and the implementation ledger agree with frozen
  semantics.
- Each safely implementable phase is committed independently with its tests.
- Ambiguous legacy inputs fail closed until typed facts disambiguate them.
- Verification infrastructure recovery cannot consume or grant product
  Development attempts.
- No timeout accepts authorization, resolves failure, verifies a product, or
  revises a PLAN.
- Full regression results and any human-authority design block are recorded in
  `docs/recovery-architecture-implementation-plan.md`.

## Live ledger

| Phase | State | Notes |
| --- | --- | --- |
| 0 | complete | Existing unified-event, context, hook, shadow-policy, and architecture-document work was preserved and audited as candidate input; frozen normative documents were reconciled. |
| A | complete | Added a standalone pure seven-class classifier and a fail-soft, read-only status projection over current authoritative artifacts. Ambiguous legacy signals fail closed; completion and real waits remain no-failure. Validation: 28 focused, 572 architecture-sensitive, 2651 full tests; Ruff, mypy, and diff checks pass. |
| B | complete | Added backward-compatible typed provenance for overloaded vNext failure producers, durable model-result cause/subtype, and raw `stop_unhandled` route facts. Retry registries were merged only where identity already existed; semantically distinct sets remain separate. Routing, recovery eligibility, Development commencement, all epoch windows, and global budgets are unchanged. Validation: 198 focused, 73 stage-attempt compatibility, 2694 full tests; Ruff, mypy, and diff checks pass. |
| C | complete | Added a narrow frozen Controller policy context and validated six-route projection. The old routing precedence now lives in one pure policy function; the legacy router is an adapter. Five deterministic same-stage/finalizer recovery signals project to `RETRY_CURRENT_EXECUTION`; ambiguous branches retain their old action with no semantic route. No classifier, event ledger, model text, operator prose, or candidate shadow policy enters authority. Validation: 22 policy, 50 focused, 219 architecture-sensitive, 2716 full tests; Ruff, mypy (147 source files), and diff checks pass. |
| D | complete | Added fixed two-attempt Verification Infrastructure recovery for mechanically typed transient launcher failures. Preflight remains mandatory, attempts are reserved before execution, repeated facts stop as no progress, and Development/global budgets are unchanged. |
| E | complete | Added exact-result-bound, append-only Verification Failure diagnosis. Controller mapping permits only Product Repair, Verification Repair, bounded unresolved diagnosis, or Failure Escalation; no model output owns a route. |
| F | complete | Added explicit human-request semantics and a persisted no-timeout Requirement Authorization proposal. Generic approval/application remains intentionally unavailable until PLAN, Snapshot, Audit, and verification authority can be rebound safely. |
| G | landed for typed requests (2026-08-25, follow-up plan 2.4, rulings D2/D2a); legacy remains gated | The capability-driven schema (closed decision-kind registry + closed option enumeration + capability declarations) supplies the mechanical authority proof for typed `stage_decision` requests: they pass the frozen `phase_g_timeout_eligible` gate and receive the normalized 30-minute protocol floor. Legacy free-text requests remain `UNPROVEN_LEGACY` at their 15-minute grandfathered default; the gate contract itself is unchanged. |
| H | complete | Added frozen advisory recovery status to text and JSON output, including failure/request semantics, allowed actions, recommendation, relevant budgets, authority, and fail-soft observability warnings. Final validation: 82 focused, 283 architecture-sensitive, and 2757 full tests; Ruff, mypy (152 source files), and diff checks pass. |

## Final architecture review

The repository-wide re-audit required by the master task is recorded in
`docs/recovery-architecture-implementation-plan.md`. It found no new authority
violation and no hidden second authoritative recovery policy. Remaining string
comparisons are either low-level execution classification, Controller lifecycle
gates, budget eligibility, or explicit legacy compatibility seams.

This record closes under Definition of Done case B: every phase that can be
safely completed under the frozen authority rules is implemented and committed.
Phase G timeout normalization and generic Requirement Authorization application
remain blocked on explicit, mechanically enforceable authority-preservation
design. Neither gap is permission to weaken the current hard stops.

**Addendum (2026-08-25).** The follow-up plan
(`docs/tasks/architecture_followup_plan.md`, rulings D2/D2a, item 2.4) landed
the authority-preservation design for Phase G via the capability-driven
schema: typed decision requests pass the frozen gate and receive the
normalized wait, while legacy requests keep their grandfathered behavior.
Generic Requirement Authorization application remains blocked pending ruling
D3.

**Addendum (2026-08-28) — Recovery Reachability R0–R6 (implemented and
validated).** The recovery-reachability plan
(`docs/tasks/recovery_reachability_r0_r6_implementation_plan.md`) closed the
gap between failure classification and executable recovery. Status per the
frozen implemented/validated/designed/planned vocabulary:

- **implemented + validated** — Controller-owned recovery-action registry
  (`recovery_action_registry.py`) with the frozen terminal-producer
  inventory (28 rows; a conformance test scans production modules for
  `blocked` writers) and the pure `project_recovery_actions` eligibility
  projection; canonical no-execution verification-definition admission at
  every PLAN-authority seam plus the two-phase human-approved
  `autonomous-revise-verification` repair (resume at verification, never
  Development); `autonomous-repair-verification-recovery` mechanical
  reconstruction (six evidence-derived cases, structured human choice for
  contradictions); `autonomous-reconcile-plan-state` /
  `autonomous-recover-plan` (field-level authority from immutable revision
  history, snapshot/prior-revision/approved-candidate recovery,
  blocked-graph diagnosis with cause routing);
  `autonomous-repair-requirement-authority` (pointer rebuild/rollback/new
  revision from validated frozen evidence, damaged authority preserved);
  provenance-aware `development_blocked` advertisement (the exhausted-stage
  revision is advertised only on typed proof of an exactly-exhausted
  current stage) and status text/JSON rendering of admissible actions with
  dispositions and ineligibility reasons; the seven-fixture deterministic
  fault lab plus the six named regression paths.
- **designed (not implemented)** — none of this work introduces a new
  taxonomy or a second verification policy; the seven-class vocabulary,
  six-route registry, budgets, attempts, replay identity, and legacy
  loading are unchanged.
- **planned** — nothing from this plan remains open; the external/terminal
  dispositions (environment repair, protocol-artifact repair, the reserved
  `human_decision_required` reason, contradictory-evidence choices) are
  declared boundaries, not pending work.

No timeout, model output, classification label, or operator prose gained
authority; every repair is a mechanical projection of durable evidence
preceded by an immutable audit record.

**Addendum (2026-08-28, later) — original completion report corrected.**
Independent review of baseline `b2669c9` found five contract-level gaps
(`docs/tasks/recovery_reachability_post_review_correction.md`); the R0–R6
completion report above overstated conformance, and all five findings were
fixed forward (never amended/rebased): F1 `c3719ea` shared one deep
artifact-aware eligibility validator (`recovery_action_eligibility.py`)
consumed identically by status and every command entry point; F2 `c4e840a`
made verification-revision apply a phase-explicit replayable transaction
(no converged-without-verification replay); F3 `350de02` enforced canonical
no-execution admission plus provable-history preservation on every
recover-plan source; F4 `d7bf0b5` made every R2/R3/R4 multi-artifact repair
diagnose all conflicts first, persist a content-addressed immutable intent
record before the first authority write, advance a durable phase journal
at each write boundary, and converge idempotently after injected crashes
(no duplicated durable verification results, ledger records, frozen
revisions, or audit; external command execution is at least once);
F5 `6541725` replaced the module-name conformance scan with per-write-site
producer-ID declarations (`terminal_producer.py`) compared exactly against
the inventory. The remaining external/terminal dispositions are unchanged
declared boundaries. Full gates after correction: 2874 tests, Ruff clean,
mypy 165 source files clean, `git diff --check b2669c9..HEAD` clean.

**Addendum (2026-08-28, latest) — second post-review correction.** A second
review of baseline `d361ee9` verified four further gaps
(`docs/tasks/recovery_reachability_second_post_review_correction.md`), all
fixed forward: C1 `63a9613` one request-aware PLAN-recovery admission
service (`evaluate_plan_recovery_sources`) shared by status projection, CLI
gating, and `recover_plan` — a sole forbidden snapshot/prior source is never
advertised or applied, and a valid `--plan-file ... --approve` request
reaches the service when no mechanical source exists; C2 `7198fc4` an
unreadable or integrity-invalid recovery ledger fails closed with a typed
rejection (never empty attempt bounds) preserving every byte; C3 `de9d1bf`
external verification-command execution frozen as at-least-once with the
guarantees on the durable boundary (one bound result authoritative, progress
applied at most once) and all contradictory exactly-once provider-execution
claims removed; C4 `4385678` the four mutable transaction journals replace
phases through the shared `runtime_json.atomic_write_json`. A follow-up
evidence correction tightened the journal crash injection to the
`os.replace` boundary itself (direct primitive tests plus destination-path
filtered transaction injection; the ledger claims only the windows actually
tested). Final gates: 2889 tests, Ruff clean, mypy 165 source files clean,
`git diff --check d361ee9..HEAD` clean, status clean.

**Addendum (2026-08-28, final) — reproduced VREV progress-source defect,
corrected.** Real evidence after `fd4d001`: a VREV transaction at base
revision 14 produced the authoritative revision-15 PLAN with 45 stages,
every replacement verification command passed, and the journal claimed
`converged` — yet stage-042 stayed `in_progress` and the state mirrors
stayed at revision 14 / 41 completed with
`bootstrap PLAN must not exceed 30 stages, got 45`. Root cause:
`verification_revision` cleared the obsolete runtime snapshot before
`apply_plan_progress`, which classifies every missing snapshot as a
first-call bootstrap and ran the human-revised lifetime PLAN through
`normalize_bootstrap_plan` (bootstrap-only bound), then journaled
`progress_applied`/`converged` without proving progress. Corrections:
the revised PLAN is pinned as the authoritative runtime source
(fresh snapshot after the obsolete one is cleared, re-pinned idempotently
on every replay) before any durable continuation; `progress_applied`/
`converged` are journaled only after progress is proven (bound stage
completed plus synchronized revision/completed/current mirrors), and a
downgrading, escalating, no-op, or throwing application leaves the
journal resumable at `result_persisted` and surfaces
`VerificationRevisionApplyError`; the false-converged legacy shape heals
on replay (the unhealed-transaction probe keeps the action executable —
a converged marker alone never suppresses the progress proof) and the
heal clears only that transaction's own stale marker; the same
missing-snapshot pin was applied to the demonstrated shared callers (R2
reconstruction progress and the R3 blocked-graph completion
application). `MAX_BOOTSTRAP_PLAN_STAGES` is unchanged. Replay for an
existing unhealed proposal:
`long-agent autonomous-revise-verification --task-id <id> --approve
--proposal-id <VREV-id>`. Post-fix gates: 2894 tests, Ruff clean,
mypy 165 source files clean, `git diff --check fd4d001..HEAD` clean,
status clean.

**Addendum (2026-08-28, correction of the progress-source fix).** Two
review findings on the first fix were corrected: (1) the unhealed
probe now uses a historical healed proof — the authoritative revision
is at least the transaction result, the bound stage remains
completed, and the state mirrors the CURRENT authoritative PLAN — so
a fully healed transaction stays healed after a later legitimate
revision (a below-result plan/state revision remains unhealed), while
the active application keeps its strict exact-resulting-revision
proof; (2) the false-converged heal classifies the pre-heal failure
marker BEFORE any mutation, execution, or journal advance and clears
only the exact transaction-owned legacy bootstrap-plan rejection
shape (the reproduced incident marker); a non-neutral foreign failure
fails closed with `VerificationRevisionApplyError` leaving PLAN,
state, error, and journal bytes untouched and no new convergence
claim. Regressions cover the healed-then-advanced-to-16 case (probe
silent, action not advertised) and the foreign-marker case
(byte-preserved fail-closed). Post-correction gates: 2896 tests,
Ruff clean, mypy 165 source files clean.
