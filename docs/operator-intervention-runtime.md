# Operator Intervention Runtime

## 1. Purpose

Operator Intervention is a task-level Controller capability for explicitly
resuming bounded autonomous work after human inspection.

It is not tied to a specific failure kind, audit phase, model behavior,
Requirement, Check, verifier, or recovery scenario.

The system must not require prior knowledge of the concrete problem in order
to accept human guidance.

Primary operator surface:

    long-agent autonomous-intervene --task-id <TASK_ID> --message <GUIDANCE>

The operator supplies free-form guidance. The Controller preserves the message
verbatim and does not translate it into new Requirements, protocol rules,
verification results, approval, or completion authority.

## 2. Core invariant

Human intervention authorizes a new bounded autonomy epoch.

It does not erase history.

Historical attempts, protocol corrections, repair rounds, executions, audit
artifacts, model calls, cost, tokens, and logs remain durable and cumulative.

An autonomy epoch provides fresh bounded retry allowance relative to immutable
or durable baseline counters captured when the intervention is activated.

Global resource/accounting budgets such as cumulative model calls, token
usage, cost, and runtime are never reset by intervention.

## 3. Scope

The intervention mechanism is task-level and workflow-neutral.

It must be usable after autonomous work stops in:

- paused;
- blocked;
- human_required;
- stale-running states after the normal task lock proves no live owner exists.

completed is terminal and cannot be revived by intervention.

A genuinely live running task cannot be preempted by intervention.

waiting_input may accept and persist operator guidance, but guidance must never
be interpreted as an authoritative answer, Requirement verification decision,
PLAN approval, or other structured human decision. Existing explicit human
decision protocols retain their authority.

## 4. No failure-specific recovery policy

The intervention runtime must not branch on concrete model mistakes such as:

- particular Check IDs;
- terminal-turn mistakes;
- Evidence combinations;
- schema-error strings;
- individual Requirement failures;
- known prompt misunderstandings.

Failure detail is diagnostic context only.

Recovery is selected from Controller-owned durable workflow state.

The Controller asks:

    What durable workflow work remains authoritative and incomplete?

It does not ask:

    What named error happened?

## 5. Durable intervention identity

Each intervention receives a Controller-owned identity:

    INT-000001
    INT-000002
    ...

An intervention record must preserve at least:

- task_id;
- intervention_id;
- created_at;
- exact operator message;
- source task status;
- source last_stage_result;
- source failure_kind;
- source human_required_reason;
- source human_required_detail;
- source human_required_at;
- relevant durable workflow identities;
- autonomy-budget baselines;
- resolved recovery anchor;
- delivery state.

The operator message is immutable after creation.

Crash/retry handling must never create two effective interventions for one
partially completed activation.

## 6. Recovery anchor

A Recovery Anchor identifies a workflow location, not a failure class.

The resolver reconstructs continuation from durable Controller artifacts such
as:

- persistent PLAN and PLAN runtime snapshot;
- current in-progress logical stage;
- stage attempt state;
- recovery state;
- active Requirement Revision;
- Audit Cycle context;
- Requirement State;
- Phase B transaction journal;
- Check / Evidence / Execution artifacts;
- Verified Gate / repair artifacts;
- pending structured human input.

The resolver must validate identity consistency before activation.

Examples of workflow-level outcomes include:

    development continuation
    stage recovery/finalization
    completion audit continuation
    repair continuation
    structured human-input wait
    ordinary paused continuation

These are workflow anchors, not mappings from specific error strings.

If no safe durable anchor can be established, intervention remains fail-closed.

## 7. HUMAN_REQUIRED

HUMAN_REQUIRED remains a fail-closed autonomous stop.

Ordinary autonomous-resume must continue to reject HUMAN_REQUIRED.

Only an explicit operator intervention may authorize leaving that macro state.

The original HUMAN_REQUIRED reason/detail/timestamp remain preserved in the
intervention history.

Clearing the active HUMAN_REQUIRED fields for resumed execution must never
erase their historical record.

## 8. Autonomy epochs

Intervention creates a new bounded autonomy epoch.

Counters remain cumulative.

For a bounded retry counter:

    historical_total = durable cumulative counter
    epoch_baseline = value captured at intervention activation
    epoch_used = historical_total - epoch_baseline

Limits are enforced against epoch_used where the budget represents autonomous
retry authority for a per-failure-point protocol window: bounded protocol
correction, recovery, and autonomous repair authority. Historical counters
are never rewritten.

Stage Development attempts (PLAN `attempts` / `max_attempts`) are NOT such a
counter: they are the hard lifetime budget of one logical PLAN-stage
incarnation (see §25). Global resource budgets are likewise excluded from
epoch resetting.

## 9. Operator guidance delivery

Operator guidance is a runtime-level concern.

The authoritative delivery seam is AutonomousInvocationService.

The next eligible model invocation receives an appended section equivalent to:

    ## Human operator guidance

    <exact operator message>

The guidance must not replace the node's authoritative prompt, Requirement
sources, protocol contract, JSON Schema, permissions, or Controller state.

Delivery must be durable and crash-safe.

A guidance message must not silently remain active forever. Its delivery must
be recorded against an invocation identity/call sequence and then retired
according to the intervention delivery contract.

## 10. Authority boundaries

Operator guidance alone cannot:

- declare TASK_COMPLETE;
- mark a Requirement verified;
- approve a pending Human Verification Request;
- rewrite a frozen Requirement Revision;
- fabricate Check/Evidence/Execution identities;
- bypass transaction reconciliation;
- bypass snapshot/Requirement identity validation;
- bypass repository or runtime safety checks;
- silently increase global resource budgets;
- authorize a Development attempt past an exhausted PLAN stage budget
  (§25; an approved PLAN revision is the explicit human authority for
  that, and it replaces the stage rather than exceeding its budget).

Existing dedicated human authority protocols remain authoritative where a
structured human decision is required.

## 11. Resume safety

Before resuming, the Controller must:

1. acquire the autonomous task lock;
2. reload current durable state;
3. reject completed tasks;
4. reject genuinely live running tasks;
5. reconcile incomplete Controller transactions using existing recovery logic;
6. validate durable workflow identities;
7. resolve the nearest safe workflow recovery anchor;
8. persist intervention activation before any model invocation;
9. expose the task to the normal autonomous routing machinery.

Intervention does not implement a parallel workflow engine.

After activation, normal Controller routing and existing recovery mechanisms
remain authoritative.

## 12. Crash safety

The intervention lifecycle must be replay-safe.

A crash may occur:

- after intervention intent persistence;
- after recovery-anchor resolution;
- after state activation;
- before model invocation;
- during model invocation;
- after the model returns but before guidance-delivery completion is persisted.

Retry must converge on one intervention identity and must never duplicate
budget authorization or lose the operator message.

## 13. CLI behavior

Primary command:

    autonomous-intervene

Required:

    --task-id
    --message

Optional normal lookup/state-root/json arguments may follow existing CLI
conventions.

The command itself does not run the model.

It performs only Controller-side validation, persistence, epoch activation,
and safe-resume preparation.

The operator then uses normal autonomous-resume.

## 14. Compatibility

Existing commands such as:

    autonomous-fresh-audit
    autonomous-revise-plan
    autonomous-answer
    autonomous-verify

remain valid during migration.

They may later become specialized operator actions built on shared
intervention infrastructure, but their existing authority semantics must not
be weakened.

## 15. Acceptance criteria

Implementation is acceptable only if tests demonstrate:

- one generic intervention path works across multiple stopped workflow
  locations;
- no test or production branch contains scenario-specific knowledge of the
  Cycle004 failure;
- HUMAN_REQUIRED still cannot auto-resume;
- completed cannot be revived;
- live running cannot be preempted;
- stale running can be safely recovered under the task lock;
- historical counters are unchanged;
- a new autonomy epoch uses baselines rather than counter resets;
- cumulative cost/token/call accounting is unchanged;
- existing durable transactions are reconciled rather than discarded;
- unsafe or inconsistent durable state fails closed;
- operator guidance reaches the next eligible model invocation verbatim;
- guidance is not mistaken for protocol correction or authoritative human
  verification;
- crash/retry does not duplicate intervention authority;
- existing autonomous workflows continue to pass their regression tests.

## 16. Durable artifact layout

The initial implementation uses task-global intervention identities:

    operator-interventions/
      INT-000001/
        intent.json
        activation.json

`intent.json` is immutable human input plus the durable state and autonomy
budget baselines observed when the Controller accepted the intervention.

`activation.json` is also immutable. It records the Controller-resolved
workflow Recovery Anchor that has been authorized for the new bounded
autonomy epoch.

Neither artifact performs state routing by itself.

A Recovery Anchor is intentionally opaque to the intervention ledger. The
workflow resolver owns its meaning. The intervention persistence layer must
therefore remain independent of concrete failure reasons and model mistakes.

Epoch usage is computed from durable cumulative history:

    epoch_used = current_total - intervention_baseline

Historical counters are never rewritten or reset.

## 17. Recovery Anchor resolution

Recovery Anchor resolution is workflow-driven rather than failure-driven.

The initial resolver recognizes existing durable workflow continuations:

    structured_human_input
    development_stage
    stage_recovery
    completion_audit
    ordinary_resume

These names describe existing Controller workflow locations. They are not
failure classifications.

For persistent PLAN tasks, the resolver derives continuation from PLAN
authority:

- one matching in-progress stage -> Development continuation;
- the same stage with durable recovery_required -> Stage Recovery;
- no in-progress stage and all PLAN stages complete -> Completion Audit;
- no in-progress stage and one Controller-ready stage -> Development;
- inconsistent PLAN/AutonomousState identities -> fail closed;
- unfinished PLAN with no safe ready stage -> fail closed.

This allows an Audit failure to resume Completion Audit without knowing that
the failure occurred in Phase A, Phase B, Final Verdict, protocol correction,
verification, or any particular Check.

Newly-created HUMAN_REQUIRED states preserve the pre-escalation continuation
information so non-persistent workflows do not lose their Recovery Anchor when
HUMAN_REQUIRED replaces last_stage_result.

Legacy HUMAN_REQUIRED states lacking another durable workflow authority remain
fail-closed rather than guessing a continuation.

## 18. Runtime activation

The Controller preserves workflow continuation facts immediately before the
first transition into HUMAN_REQUIRED. These facts describe workflow location;
they do not classify the concrete failure.

`autonomous-intervene`:

1. acquires the autonomous task lock;
2. reloads durable state;
3. rejects a genuinely live running process;
4. may normalize stale-running only in memory after lock/PID proof;
5. validates repository and Requirement Revision authority;
6. resolves a workflow Recovery Anchor;
7. persists immutable intervention intent and activation artifacts;
8. restores normal workflow state when safe;
9. persists the active INT-* runtime pointer;
10. exits without invoking a model.

Ordinary `autonomous-resume` remains the execution entry point.

For stale-running recovery, normalization is not persisted before intervention
artifacts become durable. A crash therefore retains the original stale-running
source state and permits deterministic retry.

For newly-created HUMAN_REQUIRED states, the preserved source workflow state is
restored without consulting `human_required_reason` or free-form detail.

Older persistent-PLAN tasks that predate source-state preservation may recover
Completion Audit only when durable PLAN authority independently proves that all
Development stages are complete. Ambiguous legacy states remain fail-closed.

## 19. Human guidance delivery

Operator guidance is injected centrally by `AutonomousInvocationService`.
Individual Development, Planning, Audit, Repair, Final Verdict, or other model
nodes do not implement their own intervention behavior.

Prompt ordering is:

    node base prompt
    environment capabilities
    human operator guidance
    node-specific post-capability protocol

The node-specific protocol remains last so free-form human guidance cannot
visually replace the node's authoritative structured-output or workflow
contract.

The operator message itself is embedded verbatim inside an explicitly
non-authoritative guidance block.

Delivery uses Controller-owned durable artifacts under the active INT identity:

    guidance-delivery-attempts/CALL-NNNNNN.json
    guidance-delivery-completion.json

The attempt is bound to the invocation's durable `active_call_sequence`.

A runner exception or process crash does not create completion authority and
does not clear the active intervention pointer. A later invocation therefore
receives the guidance again.

After `runner.run` returns normally, the Controller persists immutable
delivery completion. Guidance delivery is then retired, but the active
intervention pointer remains durable because it continues to identify the
bounded Autonomy Epoch for later Controller budget checks.

If the process crashes after completion persistence, the next invocation
observes the completion artifact and does not deliver the guidance again.

This provides at-least-once guidance delivery without allowing intervention
text to become persistent prompt policy.

## 20. Autonomy Epoch identity versus guidance delivery

`active_operator_intervention_id` identifies the currently authorized bounded
Autonomy Epoch. It is not a one-shot prompt-delivery pointer.

Human guidance is delivered only once within that epoch. Durable
`guidance-delivery-completion.json` retires the guidance after the first
successful model invocation, while the active INT identity remains available
to later Controller budget checks.

Therefore:

    INT active
      -> first model invocation receives human guidance
      -> guidance completion becomes durable
      -> later model invocations do not receive guidance again
      -> INT remains active for bounded-autonomy accounting

Entering HUMAN_REQUIRED terminates the current autonomy epoch and clears only
the active runtime INT pointer. Historical INT intent, activation, delivery,
and future budget artifacts remain immutable.

A later explicit Operator Intervention starts a new INT identity and therefore
a new finite autonomy epoch.

## 21. Autonomy Epoch budget baselines

A new Operator Intervention snapshots existing Controller-owned
bounded-autonomy counters into the immutable INT intent.

Covered counter families are:

- Auditor protocol corrections, scoped by Audit Cycle and phase;
- Audit Repair rounds, derived from immutable Repair Requests;
- recovery/finalizer attempts, scoped by logical stage count.

Historical counters are never rewritten.

When an INT epoch is active:

    epoch_usage = cumulative_current - immutable_INT_baseline

A counter scope that did not exist at activation starts with an effective
baseline of zero. Existing scopes are comprehensively snapshotted before the
INT intent becomes durable.

Without an active INT, all existing cumulative budget semantics remain
unchanged.

The following are explicitly excluded from renewable epoch authority:

- cumulative model calls;
- token usage;
- monetary cost;
- runtime;
- segment count;
- global task/stage resource limits;
- stage Development attempts (PLAN `attempts` / `max_attempts`).

Those remain cumulative across human interventions — or, for stage attempts,
a hard logical-stage lifetime budget (§25).

Renewal capability follows the durable workflow point the Recovery Anchor
restores, not a global grant. The renewable families above are only ever
consumed at their own workflow seams: an anchor that restores a
completion-audit or structured-input continuation cannot spend a recovery
window because no in-progress failed Development attempt exists at that
workflow point, and audit windows are reached only through audit execution.
No anchor of any kind reaches the stage Development budget.

## 22. Auditor protocol correction enforcement

Auditor protocol correction records remain cumulative and immutable in their
existing per-Audit-Cycle artifacts.

When no Operator Intervention epoch is active, existing behavior is unchanged.

When an INT epoch is active, protocol budget enforcement uses:

    epoch_protocol_usage
      = cumulative_protocol_corrections
      - INT baseline for (audit_cycle, phase)

The durable correction record itself is never rewritten or reset.

A protocol-correction scope created after intervention activation has an
effective baseline of zero.

The existing finite maximum remains unchanged. Human intervention therefore
reauthorizes another bounded correction window; it does not create unlimited
protocol retry authority.

### 22.1 Complete Auditor protocol coverage

Autonomy Epoch protocol-budget enforcement applies uniformly to all three
durable Auditor correction families:

- Phase A planning;
- Phase B interaction/preflight;
- final Audit Result / Final Verdict.

All three continue writing cumulative per-Audit-Cycle correction history.
Only the Controller's bounded-autonomy comparison uses epoch-effective usage.

## 23. Audit Repair epoch enforcement

Audit Repair history remains authoritative through immutable Repair Requests.
Their `repair_round` identities are never rewritten, renumbered, or deleted.

Without an active Operator Intervention, the existing cumulative
`max_audit_repair_rounds` behavior is unchanged.

With an active INT epoch:

    epoch_repair_usage
      = current durable repair round
      - INT audit_repair_round baseline

The existing maximum remains unchanged. Therefore a human intervention grants
another finite repair window without erasing previous Repair Requests.

The budget is checked before creation of the next Repair Request. When the
epoch-local maximum is exhausted, the existing
HUMAN_REQUIRED(repair_limit_reached) path remains authoritative.

## 24. Recovery epoch enforcement

Recovery requires specialized accounting because the legacy
`recovery_attempt_count` is intentionally local and may reset after a
Recovery outcome. It is therefore not safe to use directly as an immutable
epoch-baseline counter.

The runtime now additionally maintains:

    recovery_attempt_totals_by_stage

This is Controller-owned monotonic historical accounting keyed by logical
`stage_count`. It never resets when the legacy local Recovery fields reset.

Legacy behavior is unchanged when no Operator Intervention is active:
eligibility still uses the existing local same-stage Recovery budget.

During an active INT epoch, Recovery eligibility uses the monotonic per-stage
total against the immutable INT baseline:

    epoch_recovery_usage
      = historical_stage_recovery_total
      - INT recovery:<stage_count> baseline

Each real Recovery attempt increments the historical total before the model
invocation begins.

For pre-existing tasks that lack the historical map, an active same-stage
legacy `recovery_attempt_count` is treated as an authoritative lower bound.
This migrates known historical usage without rewriting or clearing it.

The local Recovery fields may continue to reset exactly as before. Such resets
cannot replenish or corrupt the active INT epoch budget.

### 24.1 Finalizer eligibility: per-attempt window vs epoch window

Recovery/finalizer windows are per-failure-point protocol windows (§25):
every Development attempt owns its own bounded local chain, opened before
the finalizer model call and retired by every accepted finalization. The
epoch view above is therefore a RENEWAL capability, never a restriction on
the already-run attempt:

    eligible
      iff  local_chain_usage  < 2
      or   epoch_recovery_usage < 2

equivalently, the effective bounded-window usage is
`min(local_chain_usage, epoch_recovery_usage)`. An intervention may
reauthorize finalization past a locally exhausted chain (fresh baseline over
the monotonic history), but it may never deny an already-run Development
attempt its ordinary per-attempt finalizer window: the finalizers that
closed EARLIER attempts of the same logical stage belong to the monotonic
history, not to the current attempt's chain.

Live R2 stage-033 incident this rules out: Development attempt 3/3
terminated with `max_turns` while an active INT (activated one logical
stage earlier, so its baselines predate the current stage slot) read
`epoch_recovery_usage = 2` from the two finalizers that had already closed
attempts 1/3 and 2/3. Recovery was wrongly deemed unavailable, and the
Stage Attempt Controller's exhaustion boundary — a Development-commencement
authority — escalated `HUMAN_REQUIRED(development_blocked)` before the
already-committed attempt received its ordinary read-only finalizer, 23 ms
after external verification had passed.

Stage-local Development budget exhaustion guards future Development
commencement (`development_commencement_authorized`,
`enforce_exhausted_stage_attempt_boundary`). Finalization entitlement
belongs to the already-run attempt through its own local chain. A stage may
legitimately become `completed 3/3` through such a finalizer; it may never
reach Development attempt 4 or `completed 4/3`.

## 25. Stage Development attempts are NOT epoch-renewable

This section replaces the original "Stage Attempt epoch enforcement"
design, in which an active INT subtracted a
`stage_attempt:<plan_revision>:<stage_id>` baseline so an exhausted 3/3
stage read as 0/3 and the next Development commencement persisted attempt 4.
That design was retired after the live R2 INT-000016 incident: a
`stage_recovery` anchor — whose operator message explicitly forbade another
Development attempt — silently reopened the exhausted stage-032 budget, and
the task durably persisted `stage-032 completed 4/3`. The renewal was
anchor-blind and guidance-blind, so `HUMAN_REQUIRED(development_blocked)`
was not a real boundary: EVERY intervention reopened it.

The architectural contract is now:

- PLAN `attempts` / `max_attempts` is the hard Controller-owned lifetime
  budget of one logical PLAN-stage incarnation
  (docs/agent/PROTOCOL.md, `stage_attempt_budget`):
  `0 <= attempts <= max_attempts` must always hold in Controller-written
  PLAN state.
- No Operator Intervention — regardless of Recovery Anchor, epoch
  baselines, or guidance text — renews, extends, or reinterprets that
  budget. Stage-attempt enforcement always compares the cumulative PLAN
  count directly, with and without an active INT.
- A `stage_recovery` anchor reauthorizes the bounded Recovery/finalizer
  window needed to resume the failure point (§24). A Recovery finalizer
  may complete an already-implemented stage at exactly 3/3; it may never
  turn 3/3 into 4/3.
- A `development_stage` anchor over a blocked stage restores Controller
  routing state and marks one same-stage retry as pending, but the
  attempt-commencement seam still owns the refusal: over an exhausted
  stage it escalates the existing HUMAN_REQUIRED(development_blocked)
  boundary instead of committing attempt N+1.
- The supported mechanism for more Development on an exhausted logical
  stage is an explicit human-approved PLAN revision: the replacement
  stage is a fresh incarnation reset to `attempts = 0` /
  `max_attempts = 3`, and no old stage is mutated past its budget.

Legacy INT intents created by older framework versions may still contain
immutable `stage_attempt:...` baseline entries. They are inert: no runtime
reader consults that key family, and new activations no longer snapshot it.


## 26. Explicit intervention supersession

An active INT is an Autonomy Epoch authority, not a permanent lock against
future human intervention.

Replaying the exact same human command against the exact same source workflow
facts and durable Recovery Anchor is idempotent and reuses the existing INT.

A later explicit intervention whose guidance, source workflow facts, or durable
Recovery Anchor differs allocates a fresh INT and fresh cumulative autonomy
baselines. The older INT and all of its guidance-delivery artifacts remain
immutable historical records; only the active state pointer moves to the new
epoch.

No live `running` task may be superseded. The existing task lock and stale
process proof remain mandatory.

## 27. Development attempt prompt accounting

This section replaces the retired "Epoch-local Development attempt prompt"
design. Because stage Development attempts are never epoch-renewable (§25),
PLAN `attempts` can never exceed `max_attempts`, and a retry prompt can
only ever truthfully report the lifetime count:

    Stage attempt: N of max for stage-XXX.

There is no epoch-local Development attempt rendering, and no "historical 4"
display, because that state must never be persisted. (Recovery prompts
independently report the epoch-window recovery usage under §24.)

## 28. Required global Audit Repair baseline

Audit Repair is a task-global pre-existing bounded-autonomy counter. Unlike
audit-cycle or PLAN-stage scopes that may genuinely be created after an INT,
its baseline must always be present in every newly activated intervention.

If an active INT lacks the Audit Repair baseline, runtime enforcement fails
closed with an epoch-accounting integrity error rather than treating the scope
as newly created.
