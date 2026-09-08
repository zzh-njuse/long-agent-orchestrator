# Autonomous Lifecycle Continuation (Round 2)

## 1. The `autonomous-resume` contract

One operator command —

    autonomous-resume

means:

> continue autonomous work from the persisted checkpoint until a TRUE
> operator boundary is reached.

It does NOT mean "perform one locally-complete phase and return to the
operator even though the next safe deterministic action is already
known". Before Round 2 the default (non-`--continuous`) resume executed
exactly one phase per invocation, and even `--continuous` invocations
stopped at two seams (audit-to-repair, and plan-exhaustion reached
through the development node). Those boundaries required the operator to
call `autonomous-resume` again purely to trigger a transition the
Controller had already computed.

Legacy `autonomous-start` obeys the same contract after its first
Development stage. Persistent-plan start first performs planning only and
stops at the no-timeout `initial_plan_approval` boundary; approval itself
does not run Development, and a later explicit resume enters the normal
continuation loop at `stage-001`.

Central principle:

    NORMAL PROGRESS CONTINUES.
    ONLY A TRUE OPERATOR BOUNDARY STOPS.

## 2. Internal progress events vs. operator stop boundaries

Persisted event fields describe WHAT the last internal action produced.
They do not, by themselves, decide WHEN the top-level process returns:

- `last_stage_result = "stage_complete"` — useful persisted history of
  the last stage; it does not imply "the process must stop now".
- `last_stage_result = "plan_exhausted"` — a meaningful internal event
  ("the persistent PLAN has no remaining pending stage"); when the
  lifecycle requires a Completion Audit next, it routes there
  automatically instead of handing off to the operator.
- `handoff_ready`, `recovery_required`, `pending_input_type` — routing
  facts consumed by the deterministic policy, not stop commands.

The STOP decision is owned by the routing policy (§3) plus the explicit
boundaries in §10. Observability is preserved: every event field is
still persisted, and the lifecycle loop writes one SQLite graph
checkpoint per control step.

## 3. Deterministic continuation ownership

Two modules own the control plane; the model owns none of it:

- `autonomous_routing.decide_autonomous_next_action` — the
  side-effect-free, typed, table-driven policy answering:
  "given the persisted task state, what is the next lifecycle action?"
  Its outcomes are the existing graph nodes:
  `run_development_stage`, `run_completion_audit`, `run_recovery`,
  `handle_waiting_input`, `pause_max_stages`, `stop`, `stop_unhandled`.
- `autonomous_lifecycle.run_autonomous_lifecycle` — the loop driver
  answering: "how long does one invocation keep executing those
  actions?" It repeatedly persists one graph control step
  (`run_autonomous_graph_control_step`) until an action node answers
  `break` or the no-progress guard trips (§12).

The graph action handlers (`autonomous_graph_handlers`) bind runtime
implementations to the nodes and answer `continue`/`break` per action.
`vnext_control_flow.completion_audit_permits_continuation` is the single
shared predicate deciding whether one completion-audit result may
continue the loop (used identically by the graph node and the explicit
resume seam).

The model (Claude) never chooses lifecycle transitions. It produces
stage results, audit verdicts, and repair plans; the Controller
classifies them and routes.

## 4. Stage -> Stage continuation

A successful stage completion with another runnable stage pending
continues directly to the next stage in the same invocation:

- the completed stage is durably persisted (PLAN.json progress +
  `autonomous-state.json`) BEFORE the next stage begins — there is no
  in-memory mega-transaction;
- a crash between stages resumes from the persisted checkpoint: the
  next resume re-derives the next action from durable state, and an
  already-completed stage is never re-executed (stage selection only
  picks dependency-ready pending stages; completed stages are never
  reopened);
- dependencies, stage-local attempt budgets (`attempts` /
  `max_attempts`), and same-stage retry classification are unchanged;
  retries of the same logical stage never consume the global
  `max_stages` budget.

## 5. `plan_exhausted` -> Completion Audit handoff

When the persistent PLAN has no remaining pending work and the lifecycle
requires the Completion Audit, the transition is automatic:

- the normal path: the final stage's verified completion sets
  `last_stage_result = "plan_exhausted"` inside `apply_plan_progress`;
  routing then selects `run_completion_audit` on the next control step;
- the resolution path: when a human stage decision is resolved after the
  final stage, the waiting-input handler restores
  `stage_complete + handoff_ready`; the development node finds no ready
  stage and returns `continue` (Round 2: previously `break`), so ROUTING
  — not the node — transitions into the audit. A terminal verdict
  produced at that seam (`blocked`, `human_required`) is stopped by
  routing on the immediately following step.

If plan exhaustion means something different in another mode (legacy
non-plan tasks never produce `plan_exhausted`), the transition is
context-aware by construction: only the routing table's
`plan_required and last_stage_result == "plan_exhausted"` shape routes
to the audit.

## 6. Audit -> Repair continuation

A Completion Audit that produces repairable findings:

1. persists the immutable Repair Request;
2. runs Development repair planning and commits the repair PLAN
   (revision advanced, repair stages appended — durable);
3. routes the state to the ordinary Development-ready shape
   (`paused + handoff_ready + stage_complete`).

The existence of the committed repair PLAN is itself evidence that the
Controller already knows the next action. Round 2: the first repair
stage starts in the SAME invocation — both in the graph loop and in the
explicit resume seam, which now uses the same shared predicate
(`completion_audit_permits_continuation`) as the graph node.

Legacy/inconclusive completion audits that return `plan_exhausted`
without installing any next deterministic action still stop and return
to the operator (an operator-driven re-audit remains possible).

## 7. Repair -> Audit loop, and multiple repair rounds

When repair stages exhaust the appended repair PLAN, the normal
plan-exhaustion path (§5) routes back into the Completion Audit. A
single invocation may therefore traverse:

    stages -> audit -> repair 1 -> audit -> repair 2 -> audit -> complete

bounded by the existing Controller-owned budgets (§10, §11). The loop
does NOT assume the first repair succeeds. Audit re-entry always uses
the Round 1 verdict pipeline: SemanticVerdictProposal -> Audit Result
Canonicalizer -> unchanged strict Validator -> persistence.

## 8. Durable checkpoints

Every lifecycle action is transactional between durable artifacts:

- stage commencement: PLAN `begin_plan_stage` + runtime snapshot +
  state persisted before the model call;
- stage completion: verification result + PLAN `finish_plan_stage` +
  state persisted before the next control step;
- audit: per-cycle artifacts under `audit/cycle-NNN/` (append-only) +
  authoritative completion-state persistence through
  `persist_authoritative_completion_state`;
- repair: immutable Repair Request + committed repair PLAN (revision
  advanced) + routed state;
- each control step is additionally checkpointed in
  `autonomous-graph.sqlite3`.

Nothing durable lives only in process memory.

## 9. Crash / resume behavior

A later `autonomous-resume` after a crash at ANY boundary infers the
next safe action from durable state:

1. crash after Stage N persisted, before Stage N+1 starts — Stage N+1
   runs; Stage N is never repeated;
2. crash after the final stage persisted, before the audit — the resume
   routes directly into the Completion Audit (`plan_exhausted` shape);
3. crash after the Audit Result persisted, before repair continuation —
   the committed Repair Request/PLAN replay idempotently
   (`route_committed_repair_plan` distinguishes `routed`,
   `already_routed`, `development_progressed`; no duplicate RRQ);
4. crash after repair stages were appended, before the first repair
   stage — the routed Development-ready state selects the pending
   repair stage;
5. crash after a verified final audit, before the completion marker —
   `persist_authoritative_completion_state` re-persists idempotently;
   a re-audit of an accepted state does not create a duplicate cycle
   bootstrap (the audit runtime resolves the existing cycle).

No accepted work is rerun; append-only histories are never rewritten.

## 10. True operator boundaries (the ONLY stops)

Control returns to the operator exactly for:

1. HUMAN-FACING OR EXPLICIT RECOVERY BOUNDARY — the legacy
   `human_required` macro state may represent Failure Escalation or a
   Requirement authorization stop; it is not uniformly a Human Decision.
   Unresolved pending input may represent a candidate stage Decision, PLAN
   Revision, Human Verification, or the initial PLAN approval gate
   (`initial_plan_approval`: planning-only bootstrap persisted the PLAN and
   waits for approve / revise / reject before any Development can start),
   each with the timeout contract in
   `docs/human-autonomy-boundary.md`. Routing shapes classified
   `stop_unhandled` (for example `handoff_invalid`,
   `verification_timeout`, `verification_setup_error`, or
   `verification_rejected`) are failure/operator stops, not ordinary
   Decisions;
2. HARD BUDGET — `pause_max_stages` (distinct
   logical stages per invocation, default 20, same-stage retries
   excluded); stage-local attempt budget exhaustion
   (`HUMAN_REQUIRED(development_blocked)`); `max_audit_repair_rounds`;
   audit protocol/interaction budgets
   (`HUMAN_REQUIRED(audit_protocol_failed)`). An exhausted local
   recovery chain (2 attempts for the failed Development attempt) is
   NOT by itself a boundary: it means the
   recovery strategy for the failed Development attempt is spent, so
   while the current logical Stage still has stage-local Development
   budget the loop retires the exhausted recovery epoch and continues
   the SAME invocation into the next authorized Development attempt
   (§11); only the exhausted Development budget escalates
   `HUMAN_REQUIRED(development_blocked)`;
3. NONRECOVERABLE STATE / INVARIANT FAILURE — `blocked` (corrupted
   waiting input, invalid plan, plan/state progress mismatch, ...);
4. EXPLICIT OPERATOR PAUSE / CANCELLATION — process-level (locks,
   SIGKILL); there is no in-band cancel, and a stale `running` state is
   recovered on the next resume;
5. OTHER EXPLICIT TERMINAL CONDITIONS — `completed`.

Ordinary phase completion, plan exhaustion with a mechanically-required
audit, and successful audit-to-repair planning are NOT operator
boundaries.

## 11. Bounded recovery and retries

If existing policy classifies a failure as recoverable and the budget
remains, the recovery happens inside the same invocation:

- bounded finalizer recovery (2 attempts per failed Development
  attempt) covers `max_turns`,
  `context_limit`, timeouts, `api_retry_exhausted`,
  `structured_finalizer_invalid`, and (Round 2: now uniformly, also for
  the first action of a resume/start, matching the in-loop stages)
  `no_marker` / `stage_result_invalid` / `handoff_invalid`;
- transient API retries are internal to one logical invocation and
  never consume a stage attempt;
- audit protocol correction has its own bounded budgets. Normal Phase B
  interactions are fresh sessions; when preflight atomically rejects a parsed
  candidate before any authoritative write, only its bounded correction may
  resume that same Auditor session with validator feedback. A successful
  commit clears the resume identity, while invocation/schema failures remain
  fresh.

The 2-attempt recovery budget is NOT a single lifetime budget for the
whole logical PLAN stage. It belongs to ONE failed Development
attempt:

    Development attempt fails recoverably
    -> at most 2 Recovery attempts for that failed attempt
    -> Recovery exhausted
    -> retire the local Recovery chain
    -> if the stage-local Development budget remains, the next
       authorized Development attempt
    -> that attempt owns a FRESH Recovery chain (1/2 -> 2/2) if it
       also fails recoverably

Two counters keep this explicit and must never be mixed:

- `recovery_attempt_count` — usage of the ACTIVE LOCAL chain only
  (0..2). It is reset by chain retirement, by every accepted
  finalization, and re-scoped by every development commencement, so
  the first Recovery of each new Development attempt reads 1 again.
  This is the value `autonomous-status` reports (under an active
  Operator Intervention epoch it reports the epoch-window usage from
  the canonical budget authority instead, because only that window is
  the bounded budget then).
- `recovery_attempt_totals_by_stage` — monotonic per-stage-slot
  history that may legitimately keep growing (3, 6, 9, ...). It feeds
  historical accounting and Operator Intervention epoch baselines
  only, and is never the numeric value of a fresh local chain.

When the local finalizer recovery chain is exhausted over a
terminated recoverable Development attempt while the stage-local
Development budget still has room, the recovery node does not pause:
it retires the exhausted recovery epoch (the single canonical reset;
the monotonic per-stage recovery history stays intact) and authorizes
the next Development attempt through the existing Stage Attempt
Controller machinery — the `stage_attempt_retry_pending` marker, which
routes to `run_development_stage` and is committed and counted by
`commit_pending_stage_attempt` at the development commencement
(`attempts` 1/3 -> 2/3, then likewise 2/3 -> 3/3). No manual
autonomous-resume is required merely because Recovery was exhausted.
At 3/3 the canonical `HUMAN_REQUIRED(development_blocked)` boundary
wins and attempt 4 never starts — including under an active Operator
Intervention epoch, which reauthorizes Recovery windows but never the
stage Development budget (the explicit human path for more Development
on an exhausted stage is an approved PLAN revision).

Persistent-PLAN tasks add ONE bounded structural continuation for the
specific failure mode of repeated Development max-turn exhaustion. The
reroute above authorizes exactly ONE context-enriched Development retry
per logical stage, keyed durably by stage ID
(`context_enriched_retry_stage_id`); its prompt carries bounded failure
context (termination reason, attempt count, stage definition, bounded
changed-file/diff-stat facts, verification evidence, and a log pointer
— never unbounded logs). When that authorized retry itself terminates
with exactly `max_turns` and spends its bounded recovery, the exhaustion
seam routes to ONE bounded automatic structural split
(`plan_stage_split`) instead of a second reroute:

    repeated max_turns exhaustion of the same stage
    -> one fresh-session read-only split proposer (Read/Glob/Grep only,
       git-snapshot guarded, own Controller-owned planning fuse)
    -> structured candidate: 2..8 ordered slices preserving every failed
       stage criterion and command VERBATIM; original proof may repeat,
       and focused commands may be added subject to canonical admission
    -> Controller stamps identity/lineage from durable facts
    -> deterministic validation + audit-before-mutation application
       (revision +1; slice 1 keeps the source ID as a fresh incarnation
       with attempts = 0 and its own single authorized retry)
    -> lifecycle continues from the approved-revision continuation shape

The proposer has no Development authority and no semantic authority:
any rewording or invention of criteria, dropping of source coverage, or
added command that fails canonical admission — and any stale, replayed,
malformed, or crash-divergent proposal, proposer invocation
error, unloadable PLAN, or missing source stage — fails closed to the
existing `HUMAN_REQUIRED(development_blocked)` boundary with
`failure_signal_provenance` (`producer_domain = plan_stage_split`,
`cause = automatic_split_unavailable`). A split can only fire while the
stage-local budget still has room (`attempts < max_attempts`), never
authorizes an attempt beyond `max_attempts`, never changes the approved
PLAN-level Development max-turn fuse (`execution_policy`), and is
bounded per PLAN (a stage ID is split at most once; at most
`MAX_STAGE_SPLITS_PER_PLAN` applied splits; never past the 999-stage
capacity).

This authorization chain owns EVERY Development continuation of a
terminated attempt, including the legacy direct invocation of a plain
`autonomous-resume` (live R2 lost one attempt there: the resumed call
completed the Stage while PLAN still carried the pre-call snapshot's
count). A resumed terminated attempt whose next invocation has no
committed attempt yet (`uncommitted_development_continuation`: a
pending marker, or a live recovery epoch over the terminated-attempt
shape, with routing able to act) delegates to the routing-driven
lifecycle instead of invoking the model directly, so bounded recovery
still runs first, the reroute commits the attempt durably BEFORE the
model call, and completion can never write a stale count back. The one
exception is the committed-attempt crash window — a retired recovery
epoch with a cleared marker means `commit_pending_stage_attempt`
already spent the increment, so the resume continues THAT attempt
without a second one.

Retry loops remain bounded by these existing budgets; Round 2 does not
extend any of them.

## 12. No-progress / runaway protection

Continuous execution must not create an infinite control loop. The
existing hard budgets (§10, §11) bound legitimate long work. As a final
backstop, `autonomous_lifecycle.run_autonomous_lifecycle` carries a
progress-aware no-progress guard:

- after every continuing control step it compares
  `durable_progress_fingerprint(state)` — semantic durable fields only
  (status, stage/plan progress, recovery bookkeeping, human-input
  lifecycle, routing facts). Volatile telemetry (progress counters,
  call/budget numbers, timestamps, environment capabilities) is
  deliberately EXCLUDED, so re-issuing identical model calls without
  durable change is NOT progress;
- when `DEFAULT_MAX_NO_PROGRESS_STEPS` (3) CONSECUTIVE steps change no
  durable state, the invocation stops itself, persists
  `status = "paused"` with `lifecycle_no_progress_triggered_at` /
  `lifecycle_no_progress_detail`, and returns to the operator.

This is not a cap on total transitions: any step that advances durable
state resets the streak, so a legitimate many-stage plan (tested to 12
stages and bounded only by `max_stages`) never trips it.

## 13. Compatibility

- OLD PAUSED CHECKPOINTS — a checkpoint persisted by pre-Round-2 code
  loads and resumes with NO migration, NO state editing, NO fresh
  audit, and NO task recreation:
  - `status=paused`, `last_stage_result=stage_complete`,
    `handoff_ready=True`, pending plan stages (the frozen R2 benchmark
    shape): the resume selects the next pending stage and continues
    through audit/repair to a true boundary;
  - `status=paused`, `last_stage_result=plan_exhausted`: the resume
    routes directly into the Completion Audit;
  - existing persisted completed Audit Results from Round 1 remain
    valid and authoritative.
- OPERATOR INTERVENTION — `autonomous-intervene` semantics are
  unchanged. After intervene -> resume, the task resumes from the
  persisted intervention/recovery anchor (e.g.
  `paused + verification_failed`, a same-stage retryable shape) and,
  once that local issue is resolved, continues autonomously to the next
  true boundary. Intervention is not itself a reason to pause again
  after one successful local step; intervention provenance/history
  artifacts are unchanged.
- `--continuous` — the flag now ONLY controls whether an unresolved
  human decision is waited for inline (up to `--human-wait-minutes`,
  then fallback) instead of returning to the operator immediately.
  Multi-phase continuation is no longer gated by it.
- EXECUTION POLICY AND RETRY MARKER — old checkpoints lacking
  `execution_policy` resume under the historical per-task `max_turns`;
  states persisted before the split chain load without
  `context_enriched_retry_stage_id` (the one-shot retry authorization
  simply starts unset). Existing recovery and human-approved PLAN
  revision workflows are unchanged: a human-approved revision and an
  applied structural split are the two authorized fresh-incarnation
  sources, and both sync seams clear the one-shot retry marker so the
  fresh incarnation owns its own single authorized retry.
- CLI exit codes are unchanged: `completed` -> 0; `paused` /
  `waiting_input` -> 1; `blocked` -> 2; `human_required` -> 3. A
  successful internal transition (`stage_complete`, `plan_exhausted`)
  never ends the top-level process by itself.

## 14. What a future change MUST NOT reintroduce

Do not add an early return / loop break merely because a phase
completed locally. Every new stop condition must be justifiable as one
of the true operator boundaries in §10, and every new continuation must
be expressed in the routing table (or a typed predicate like
`completion_audit_permits_continuation`) — never decided by the model
and never implemented as ad-hoc recursive `autonomous-resume`
invocation. Regression coverage lives in
`tests/test_autonomous_lifecycle_continuation.py`.
