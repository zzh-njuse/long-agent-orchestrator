# Structured Stage Protocol

> Current operational baseline: this document describes the persistent-plan
> control plane through commit d337d6d. Development, external verification,
> structured finalization, human diagnosis, and explicit re-verification have
> separate authority boundaries. Historical architecture documents may describe
> earlier recovery behavior.


This document defines the contract between Claude Code and the outer
orchestrator for autonomous long-running tasks.

## 1. Sources of truth

STAGE_RESULT.json is the structured declaration produced by a normal
Development Claude stage.

It declares:

- requested stage or task outcome;
- model-reported verification summary;
- optional human request.

For persistent-plan verification commands, the orchestrator-owned external
verifier is authoritative for actual command execution facts, including status,
exit code, stdout, stderr, and pass/fail state.

A model-authored verification claim cannot override conflicting verifier
evidence.

Final machine state is determined by the orchestrator from:

- valid structured stage output;
- authoritative verifier evidence;
- HANDOFF validation;
- persistent PLAN state;
- structured finalizer judgment when applicable.

HANDOFF.md and DECISIONS.md remain required human-readable records, but they do
not override authoritative machine evidence.

## 1.1 Persistent plan contract

When `autonomous-start` uses `--persistent-plan`, a dedicated read-only
planning invocation proposes the complete `docs/agent/PLAN.json` content.
The Controller validates and persists it, then blocks at initial human
approval before any implementation stage can begin.

The planning model owns the proposed technical decomposition: ordered stage
IDs, objectives, dependencies, acceptance criteria, verification commands,
and the unified Development max-turn fuse. The human owns approval of the
exact revision and content fingerprint; approval itself never starts
Development.

Stage IDs must be contiguous (`stage-001`, `stage-002`, ...), and dependencies
may reference only earlier stages. The plan must include integration and final
verification work.

One technical capacity bound applies: `MAX_PLAN_STAGES` = 999, the exact size
of the three-digit `stage-[0-9]{3}` ID namespace. The initial model-authored
bootstrap decomposition is NOT separately stage-capped: a bootstrap PLAN may
use as many stages as the task genuinely needs, up to the namespace bound.
Over the PLAN's lifetime the stage count may still grow only through
Controller-mediated paths — human-approved PLAN revisions, Task Audit
repair-stage appends, and bounded automatic structural stage splits (§8.6) —
and never beyond the lifetime bound.

Runtime fields are controlled exclusively by the orchestrator:

```text
status: pending | in_progress | completed | blocked
attempts
max_attempts
completed_stage_number
last_summary
```

During bootstrap, any model-authored runtime values are discarded. Before each
later development call, the orchestrator marks exactly one dependency-ready
stage `in_progress` and stores a private snapshot under the task state root.
If Claude edits PLAN.json during that call, the snapshot is restored before
progress is applied. This lets Claude plan the work without letting a model
response forge completion state.

A verified stage becomes `completed`. Failed verification returns it to
`pending` while attempts remain and marks it `blocked` after the third failed
attempt. `task_complete` is accepted only when all plan stages are complete; a
premature declaration is downgraded to `stage_complete`. If all plan stages
are complete but the last development session returns `stage_complete`, the
orchestrator launches one fresh-session completion audit. The auditor checks
the original task, full repository diff, and broad verification; it may make
only small corrections needed for truthful verification and cannot add or
rewrite plan stages. A successful audit writes `task_complete`. An inconclusive
audit pauses as `plan_exhausted` for later correction or resume. Completion
audits do not consume the normal development `max_stages` count.

The persistent plan is opt-in for new tasks and remains enabled automatically
on resume. Legacy tasks without it keep the existing stage protocol.

### Planning-only bootstrap and initial PLAN approval

When `--persistent-plan` is used, the bootstrap invocation is PLANNING-ONLY:
the model authors `docs/agent/PLAN.json` (objective, stages, acceptance
criteria, verification commands, and the proposed `execution_policy`) and the
Controller persists it. The bootstrap never edits implementation files and
never invokes Development; it runs with a read-only planning tool set under
its own Controller-owned planning budget.

After persistence the task enters a durable waiting state
(`pending_input_type = initial_plan_approval`). The human reviewer answers:

- `approve` — freezes exactly the reviewed PLAN identity on the state: the
  approved revision number plus a content fingerprint (`sha256` over the
  canonical stage decomposition). Approval NEVER invokes Development by
  itself; a later explicit `autonomous-resume` starts `stage-001`.
- `revise` (any other non-empty message) — the feedback re-enters the same
  planning-only gate; Development still cannot start.
- `reject` — the task terminates blocked.

Every Development commencement re-checks the frozen binding
(`ensure_plan_approved_for_development`): a PLAN whose revision or content
fingerprint no longer matches the approved identity fails closed. Approval
binds the exact reviewed content; PLAN changes later applied through
Controller-mediated paths (human-approved revision, structural split, Task
Audit repair) re-stamp the binding themselves. `--continuous` stops at the
approval gate like any unresolved pending input. Legacy non-persistent tasks
and pre-gate persistent checkpoints keep their historical behavior.

### Development max-turn policy (`execution_policy`)

One model-proposed, human-approved fuse governs the Development turn budget
at the PLAN level:

```text
execution_policy:
  development_max_turns: <positive integer>
  rationale: <why this budget fits the task>
```

- The bootstrap proposes the value; the initial PLAN approval freezes it.
  Invalid values (non-positive, wrong type) are rejected at validation.
- A turn is one backend-accounted agentic iteration. It is not one tool
  call, shell command, minute, message, or fixed token quantity, and its
  cost can vary by model and Harness. The value is therefore a runaway
  fuse, not an expected-use quota. The bootstrap first decomposes bounded
  stages, then recommends one unified fuse wide enough for the largest
  normally sized stage; it must not inflate the fuse to conceal a stage
  that should be split.
- Every normal Development invocation and every same-stage Development retry
  runs under exactly this fuse.
- It is NOT the budget for non-Development calls: bootstrap planning,
  structured/recovery finalizers, completion audits, and the structural
  split proposer each keep their own separate Controller-owned turn
  budgets.
- Retries, recovery, and structural splits never change the approved value.
- A narrow operator `--max-turns` override remains available for explicit
  invocations. Legacy persistent tasks without `execution_policy` resume
  with the historical per-task `max_turns` behavior.

### Stage-local Development attempt budget

A logical PLAN stage is NOT the same thing as a development attempt
(`LOGICAL_STAGE != DEVELOPMENT_ATTEMPT`). One logical stage may need several
development attempts (`stage-008` attempt 1 / attempt 2 / attempt 3 all
belong to one logical stage). The budget is the `attempts` / `max_attempts`
pair on each PLAN stage:

- `max_attempts = 3` (design default): one logical stage allows at most three
  full development attempts, INCLUDING the first execution. After attempt `N`
  (`N == max_attempts`) still produces a retryable same-stage failure, no
  attempt `N+1` may start. `0 <= attempts <= max_attempts` always holds in
  Controller-written PLAN state; a persisted `attempts > max_attempts` (for
  example a completed 4/3 stage) is never produced by Controller code.
- The budget is orchestrator-owned and durable in PLAN.json. Model-authored
  `attempts` / `max_attempts` values are discarded at bootstrap and restored
  from the pre-call snapshot during every later call; resume never resets the
  budget; crash/replay never double-counts a committed attempt.
- An Operator Intervention / Autonomy Epoch NEVER renews this budget: it is a
  hard lifetime budget, not an epoch-renewable counter. A `stage_recovery`
  anchor reauthorizes only the bounded Recovery/finalizer window for the
  failure point, and operator guidance text is non-authoritative by
  construction. `HUMAN_REQUIRED(development_blocked)` therefore means either
  the logical stage's Controller-owned Development budget is exhausted, or
  the bounded automatic split path below failed closed (§8.6); in both cases
  the structured `failure_signal_provenance` identifies the producer domain.
- Two bounded paths can continue work after a logical stage repeatedly
  exhausts its Development fuse without a valid completion: the automatic
  max-turn exhaustion chain below (one context-enriched retry, then one
  bounded structural split), and an explicit human-approved PLAN revision.
  Both produce fresh incarnations reset to `attempts = 0` /
  `max_attempts = 3`; no old stage is ever mutated past its budget.
- Moving to the next logical stage grants that stage a fresh budget.

What consumes a stage attempt:

- A. Development attempt: exactly one attempt is committed per real Worker
  development invocation for the current logical stage, durably BEFORE the
  model call starts (first attempt via the `pending -> in_progress`
  transition; same-stage retries via the retry-commencement seam).
- B. API / transient retries inside one invocation: never consume an attempt.
- C. Structured-finalizer handling: the finalizer call itself is not a
  development attempt. Its `current_stage_acceptance_incomplete` verdict
  records a retryable same-stage failure; the NEXT development commencement
  commits the next attempt.
- D. Recovery finalizers (max_turns / crash / idle timeout): not a
  development attempt.
- E. Task Audit Repair: never touches the stage attempt budget, and stage
  retries never increment `repair_round`. Repair-PLAN stages start with
  their own fresh `attempts = 0` / `max_attempts = 3` budget.

When the stage-local budget is exhausted the Controller escalates
`HUMAN_REQUIRED` with `human_required_reason = development_blocked`; the
detail identifies the logical stage ID, `attempts/max_attempts`, and the last
failure reason. Exhaustion never becomes `waiting_input(requirement_
verification)` (nothing is awaiting a Requirement confirmation) and never
silently consumes global stage budget.

### Max-turn exhaustion chain

When a Development attempt terminates with exactly `max_turns` without a
valid structured completion, the continuation chain is:

1. bounded recovery — the existing fresh-session finalizer recovery chain for
   that failed attempt;
2. on recovery exhaustion with stage-local budget remaining, exactly ONE
   automatic context-enriched Development retry for the logical stage, keyed
   durably by stage ID (`context_enriched_retry_stage_id`). The retry prompt
   carries bounded failure context: the failure kind and termination reason,
   the attempt count, the stage definition, concise prior progress (bounded
   changed-file / diff-stat facts), the authoritative verification evidence
   when present, and a pointer to the prior attempt's log — never unbounded
   log content. The retry is committed and counted by the normal stage
   attempt machinery and is subject to the persisted hard budget;
3. if that authorized retry itself terminates with exactly `max_turns` and
   spends its bounded recovery, ONE bounded automatic structural split
   (§8.6) may replace the failed stage with smaller ordered stages;
4. with no stage-local budget remaining, or when no valid split applies, the
   existing `HUMAN_REQUIRED(development_blocked)` boundary wins.

The chain never authorizes an attempt beyond `max_attempts`; a split can
only fire while the stage-local budget still has room.

### Global `max_stages` semantics

`--max-stages` bounds the number of DISTINCT logical development stages
started in one continuous run. Same-stage re-development attempts never
consume it: `stage-008` attempt 1/2/3 consumes exactly one global stage slot,
and `stage-009`'s first execution consumes the next. Same-stage retries are
therefore routed ahead of the stage-limit pause check; their own bound is the
stage-local attempt budget above. Completion audits likewise do not consume
`max_stages`. Reaching the limit pauses the run (`pause_max_stages`); it is
not a failure and does not escalate.

### vNext completion authority

When the task was started with explicitly declared authoritative Requirement
files (`autonomous-start --requirement-file ...`) an immutable Requirement
Revision is frozen and explicitly activated before Development begins. Under
an active Requirement Revision the semantics above change in exactly one way:

- Development or structured-finalizer `task_complete` never grants
  `TASK_COMPLETE`. It is mechanically treated as a PLAN-completion
  candidate: with unfinished stages it behaves as `stage_complete`; when
  every stage is complete it routes to the completion audit seam
  (`plan_exhausted`).
- Final completion is granted only by the Controller chain: Task Audit →
  Requirement State → Verified Gate → Controller Completion Authority.

Legacy tasks (no active Requirement Revision) keep the original
`task_complete` whole-task semantics described above.

## 2. One invocation, one stage

A normal Claude invocation performs at most one development stage.

When a stage completes but the overall task does not, the next normal stage
starts in a fresh Claude session. The orchestrator does not use `--resume` for
ordinary stage rotation.

Automatic recovery never resumes a maxed-out development session. When a
development invocation cannot produce a trustworthy handoff, the orchestrator
may start one independent finalizer in a fresh Claude session for that stage.

## 3. Required structured result

Before returning, Claude must create or replace:

```text
docs/agent/STAGE_RESULT.json
```

Example:

```json
{
  "schema_version": 1,
  "stage_number": 3,
  "outcome": "stage_complete",
  "summary": "Implemented the parser and added regression tests.",
  "verification": {
    "passed": true,
    "commands": [
      "uv run pytest tests/test_parser.py -q"
    ]
  },
  "human_request": null
}
```

Allowed top-level fields are exactly:

```text
schema_version
stage_number
outcome
summary
verification
human_request
```

Unknown fields are rejected.

## 4. Field rules

### `schema_version`

Must be integer `1`. Boolean values and numeric lookalikes such as `1.0` are
invalid.

### `stage_number`

Must be a positive integer and must exactly equal the stage number expected by
the orchestrator for the current invocation.

### `outcome`

Allowed values:

```text
stage_complete
task_complete
```

Use `task_complete` only when the entire original task is finished and
verified.

Under an active vNext Requirement Revision, `task_complete` is only a
development-completion claim: it requests the Controller completion audit and
never grants `TASK_COMPLETE` (see "vNext completion authority" above).

### `summary`

Must be a non-empty string describing the completed work.

### `verification`

Must contain exactly:

```json
{
  "passed": true,
  "commands": []
}
```

`passed` must reflect actual verification. `commands` must list commands that
were actually run. Every command must be a non-empty string.

### `human_request`

Use `null` when no human decision is required.

When a decision is required:

```json
{
  "question": "Should the migration delete legacy records?",
  "recommendation": "Keep them for one release.",
  "fallback": "Keep legacy records and continue."
}
```

All three strings must be non-empty after trimming whitespace.

Cross-field constraints:

- `human_request` may be present only with `outcome: "stage_complete"`.
- `task_complete` must always use `human_request: null`.
- `task_complete` requires `verification.passed: true`. A stage that records
  failed verification must use `stage_complete`, preserve the failure in the
  handoff, and leave repair work for a later development stage.

## 5. Update requirement

The orchestrator snapshots `STAGE_RESULT.json` immediately before every Claude
call.

The result is accepted only when the file is new or its bytes differ from the
pre-call snapshot. Reusing an unchanged result from an earlier invocation is
invalid.

The orchestrator then strictly parses the file and checks the expected stage
number.

Typical protocol failures include:

```text
STAGE_RESULT.json was not created by this stage
STAGE_RESULT.json was not updated by this stage
STAGE_RESULT.json was deleted by this stage
stage_number mismatch
invalid JSON
schema validation failure
```

A protocol failure does not increment the completed stage count. In continuous
mode, the orchestrator may invoke one independent finalizer to repair the
structured handoff; otherwise the task pauses.

## 6. Handoff validation

A valid structured completion is followed by validation of the human-readable
handoff documents.

The orchestrator verifies that:

- required handoff documents exist;
- `HANDOFF.md` was updated for the stage;
- protected task information was not rewritten incorrectly;
- `DECISIONS.md` remains append-only;
- stage handoff requirements are satisfied.

If structured JSON is valid but handoff validation fails, the task becomes
`handoff_invalid`, remains paused, and the completed-stage increment is rolled
back.

## 7. Human-decision flow

Human input is created exclusively from:

```text
STAGE_RESULT.json.human_request
```

The flow is:

```text
human_request
→ pending-human-input.json
→ waiting_input
→ human answer or deadline fallback
→ append decision to DECISIONS.md
→ clear pending runtime files
→ begin a fresh normal stage
```

The `Human decision` section in `HANDOFF.md` is informational only. It is reset
after the decision is applied, but it is not parsed to decide runtime state.

A pending decision does not itself increment:

- `stage_count`
- `segment_count`
- `session_generation`

Only a real Claude invocation changes invocation-related counters.

## 8. Interrupted-stage finalization

For current persistent-plan tasks, recovery uses a read-only structured
finalizer.

When Development Claude ends because of max_turns, the orchestrator first checks
whether the invocation already produced a valid new structured result.

If a valid result exists, it proceeds through the normal external-verification
and HANDOFF-validation pipeline.

If no trustworthy result exists, persistent-plan recovery may proceed as:

    preserve the current stage snapshot
    -> run orchestrator-owned external verification
    -> start one fresh structured-finalizer Claude session
    -> provide repository and verifier evidence
    -> validate the finalizer structured response
    -> controller persists HANDOFF.md and STAGE_RESULT.json
    -> validate HANDOFF
    -> apply PLAN progress only when acceptance succeeds

The persistent-plan structured finalizer:

- is read-only with respect to product implementation;
- does not run or redefine authoritative verification commands;
- does not directly edit controller-owned HANDOFF or STAGE_RESULT files;
- does not start another development stage;
- is not resumed with --resume.

If the finalizer determines that current-stage acceptance is incomplete, the
stage remains unaccepted for later repair.

A failed finalizer does not recursively start another finalizer.

idle_timeout and overall process timeout are different from max_turns.

If an interrupted Development Claude timeout session is preserved and eligible,
a later autonomous-resume may resume that same session at most once for the same
PLAN stage.

This bounded same-session recovery does not apply to max_turns or context_limit.

Legacy non-persistent tasks may retain older recovery behavior.

## 8.1 Running-call observability

Before starting Claude, the orchestrator persists an active-call record. After
the child process starts it records the Claude PID. `autonomous-status` exposes:

- exact active call kind (for example `development`, `finalizer`,
  `plan_bootstrap`, or a Task Audit phase);
- started call-attempt sequence;
- child PID and liveness;
- call start time and elapsed runtime;
- last completed call duration, terminal reason, turn count, and exit code.

This state is cleared on normal completion, process failure, and user
interruption, preventing a stopped process from looking indefinitely active.

## 8.2 External context-size protection

When enabled explicitly with `--context-guard`, the orchestrator observes
context size while Claude Code runs. The mechanism is outside Claude Code: it
does not replace the system prompt, remove tools, summarize messages, or change
the model's internal context management. Two observation sources sit behind one
guard contract, and the guard is fail-open: liveness never depends on it.

Default source: model usage (provider-agnostic). When no shim metrics file is
configured, the guard reads per-request provider usage from the Claude stream
events of the guarded process itself (`assistant` / `message_start` lines).
Per-request context size is
`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`;
cumulative `result` usage is deliberately not used. Token thresholds are
persisted and configurable:

```text
context_window_tokens      (default 200,000)
context_warning_tokens     (default 140,000 = 70% of window)
context_hard_limit_tokens  (default 170,000 = 85% of window)
```

The 85% hard limit keeps roughly 15% of the window as headroom for the final
request/response pair; rotation is placed before the range where repeated
compaction degrades quality. The defaults target a 200k-token model; operators
using smaller or larger models should scale all three values together. Because
usage events come from the guarded process's own stream, this source is
attributable to the task by construction.

Opt-in source: shim byte metrics. Only when `--context-metrics-file` is
explicitly given does the orchestrator tail the shim request-metrics NDJSON
file, reading only records appended after the current call began. Its
thresholds (`context_warning_bytes`, `context_hard_limit_bytes`) are raw
serialized request-body bytes and must not be presented as exact token counts.

The persisted settings are:

```text
context_metrics_file            (None selects the usage source)
context_window_tokens
context_warning_tokens
context_hard_limit_tokens
context_warning_bytes
context_hard_limit_bytes
context_poll_seconds
```

Threshold behavior is identical for both sources. At the warning threshold,
status health becomes `context_warning`. At the hard limit, the outer runner
terminates the current Claude process group and records `context_limit`. If the
interrupted call had already written a valid new `STAGE_RESULT.json`, that
result is accepted. Otherwise, the orchestrator starts one independent
fresh-session finalizer for the same stage. The interrupted development session
is never resumed automatically.

Provider responses containing recognized context-overflow messages, including
maximum input-length and prompt-length errors, are also classified as
`context_limit` and use the same finalizer path. A finalizer that itself cannot
produce a trustworthy handoff pauses the task rather than recursively spawning
more finalizers.

`autonomous-status` exposes the latest observed request timestamp, model, guard
level, trigger time, and rotation count, plus per-source telemetry: for the
usage source, total context tokens and the input / cache-read / cache-creation
breakdown; for the shim source, body size, message bytes, and tool bytes. The
latest completed metric remains available after rotation, while the active
guard level is cleared when the child process ends. Because the current shim
metrics format has no per-client task identifier, a guarded task using the
opt-in shim source should use a dedicated metrics stream; unrelated concurrent
requests in the same file may not be distinguishable.

## 8.3 Persistent-plan authority boundaries

Persistent-plan execution separates four responsibilities.

Development Claude:
- inspects and modifies the repository for the current stage;
- may run exploratory local checks;
- does not own authoritative PLAN advancement.

External verifier:
- runs the PLAN verification commands selected by the orchestrator;
- produces authoritative command status, exit-code, stdout, and stderr evidence.

Structured finalizer:
- independently reviews repository state and verifier evidence;
- decides whether the CURRENT persistent-plan stage satisfies acceptance;
- must not convert failing verifier evidence into a passing fact;
- does not modify product implementation.

Orchestrator:
- owns persistent state;
- validates structured outputs;
- persists controller-owned finalizer artifacts;
- validates HANDOFF protocol;
- advances PLAN progress.

Human diagnosis is optional evidence only. It cannot override repository facts,
PLAN acceptance criteria, or authoritative verifier results.

## 8.4 Failed-stage retry and human diagnosis

Eligible failed current-stage development retries receive a bounded Previous
Stage Failure Context rather than starting without failure evidence.

The context may contain:
- previous stage result;
- controller/finalizer failure reason;
- verifier stage/status/pass state;
- command status and exit code;
- bounded stdout/stderr evidence.

The operator may pass:

    --human-diagnosis <text>

This is rendered as Optional Human Diagnosis (NON-AUTHORITATIVE).

Development Claude must verify that diagnosis independently. It must not treat
human diagnosis as authoritative over the repository, PLAN, or external
verifier.

Human diagnosis is valid only for an eligible failed current-stage retry or
together with explicit current-stage re-verification.

## 8.5 Explicit current-stage re-verification

When the repository has already been repaired outside Development Claude, the
operator may run:

    --reverify-current-stage

This requires a persistent PLAN and an eligible failed or incomplete current
PLAN stage.

The control flow is:

    take and persist a fresh TASK/HANDOFF/DECISIONS snapshot
    -> run current-stage external verification
    -> invoke structured finalizer
    -> validate resulting handoff
    -> apply accepted PLAN progress

Development Claude is skipped.

Explicit re-verification does not increment normal recovery-attempt accounting.
It reuses the normal verifier/finalizer acceptance pipeline instead of manually
changing task state.

Explicit re-verification may be used after eligible verification failures,
finalizer acceptance failures, and handoff_invalid.

handoff_invalid is intentionally part of explicit re-verification eligibility
only. Ordinary autonomous-resume routing remains unchanged.

The pre-finalizer document snapshot is mandatory whenever handoff validation is
required. A missing snapshot is a control-plane error, not evidence of product
verification failure.

## 8.6 Bounded automatic structural stage splitting

Repeated Development max-turn exhaustion of one persistent-PLAN stage is the
ONLY trigger for automatic structural splitting (see the Max-turn exhaustion
chain above). When the single authorized context-enriched retry has itself
terminated with exactly `max_turns` and spent its bounded recovery, the
lifecycle routes to ONE fresh-session structural split proposer.

The proposer:

- runs in a fresh session with a read-only tool allowlist (Read, Glob,
  Grep); it never edits files, runs verification, or starts Development;
- is guarded by mechanical git snapshots before and after the call: any
  repository side effect fails the invocation closed;
- runs under its own Controller-owned planning fuse, never the approved
  Development max-turn fuse;
- returns ONE structured candidate: a reason plus 2 to 8 ordered
  replacement slices, each with at least one acceptance criterion and at
  least one verification command.

Authority boundary: the proposer may ONLY replace the failed stage. Its
slices must preserve every failed-stage acceptance criterion and verification
command VERBATIM at least once. Original criteria and commands may be repeated
when multiple slices need the same proof. New acceptance criteria are forbidden;
focused verification commands may be added, but the complete resulting PLAN
must pass canonical verification-command admission before mutation. It has no
authority over the PLAN objective, other stages, completed stages, stage IDs,
dependencies, the Development max-turn policy, or any weakening or rewording.

The Controller stamps identity and lineage (task ID, source PLAN revision,
source stage ID, PLAN content fingerprint, prior attempt count, terminating
result) from durable facts, then validates and applies the split
deterministically:

- the source stage must be the current in-progress stage over a
  recorded `max_turns` trigger with matching attempt lineage;
- the slices must preserve all source criteria and verification commands
  verbatim; criteria may only duplicate original entries, while focused
  commands may be added only if canonical command admission accepts the
  resulting PLAN;
- slice 1 keeps the source stage ID, dependencies, repair coverage, and
  attempt policy as a fresh incarnation (`status = pending`,
  `attempts = 0`); later slices are Controller-inserted with chained
  dependencies and mechanically copied repair coverage; the pristine
  suffix is renumbered with translated dependencies;
- split-loop bounds: a stage ID that was already the source of an applied
  split can never be split again, and one PLAN allows at most
  `MAX_STAGE_SPLITS_PER_PLAN` applied splits in total;
- capacity: the resulting PLAN never exceeds `MAX_PLAN_STAGES`.

An applied split is one audit-before-mutation transaction: an immutable
split audit record (proposal, current PLAN, resulting PLAN) is persisted
first; the PLAN revision increments exactly once; completed stages survive
byte-identically; the approved binding (revision + content fingerprint) is
re-stamped by the split itself so Development continues without another
human gate; and the state receives the exact continuation shape of an
approved PLAN revision. Crash replay of an interrupted split is idempotent
against the persisted audit. The approved `execution_policy`, the PLAN
objective, and requirement provenance are never changed by a split.

Deterministic checks reject reworded, invented, dropped, merged, or weakened
criteria, dropped or reworded source commands, and any added command that
fails canonical admission; stale revisions or fingerprints; a trigger other
than exact `max_turns` or mismatched attempt lineage; malformed or replayed
records against a diverged PLAN. Any rejection, proposer invocation error,
protocol violation, unloadable PLAN, or missing source stage fails closed
to the existing `HUMAN_REQUIRED(development_blocked)` boundary with
`failure_signal_provenance` `producer_domain = plan_stage_split`,
`cause = automatic_split_unavailable`. The split path never writes a
blocked state of its own, never starts Development, and never changes the
global Development max-turn value.

## 8.7 Phase B protocol-correction session continuity

Every normal Task Audit Phase B interaction begins in a fresh independent
Auditor session. An accepted candidate is fully reconciled and committed
before the Controller rebuilds authoritative context for the next fresh turn.

A candidate rejected by `PhaseBPreflightValidationError` is different:
preflight is atomic and occurs before any PBTXN, Check, EXEC, Evidence, or Check
Result write. For the existing bounded protocol-correction window only, the
Controller resumes that rejected candidate's Auditor session and supplies the
structured validator feedback plus the rejected non-authoritative payload.
This preserves inspection work without accepting any rejected action or
changing authoritative state.

The exception is deliberately narrow:

- structured-output parsing and invocation failures have no accepted candidate
  context and keep using fresh correction sessions;
- a successful commit clears the correction resume identity, so the next
  normal Phase B interaction is fresh;
- the resumed correction consumes the same durable per-cycle Phase B
  protocol-correction budget; rejected candidates do not consume the separate
  committed-nonterminal interaction limit;
- budget exhaustion still fails closed to
  `HUMAN_REQUIRED(audit_protocol_failed)`.

## 9. State transition summary

```text
valid stage_complete + no human_request
→ paused/handoff_ready
→ fresh session for next stage

valid stage_complete + human_request
→ waiting_input

valid task_complete (legacy task: no active Requirement Revision)
→ completed

valid task_complete (vNext task: active Requirement Revision)
→ mechanically downgraded to a PLAN-completion candidate
→ last stage complete: plan_exhausted → Controller completion audit seam
→ earlier stage: continue with the next dependency-ready plan stage
→ TASK_COMPLETE only via Task Audit → Verified Gate → Completion Authority

valid structured result + invalid handoff
→ paused + handoff_invalid

missing, stale, or invalid structured result
→ one fresh-session finalizer in continuous mode
→ otherwise paused + stage_result_invalid

max_turns without valid structured result
→ one fresh-session finalizer attempt

persistent plan + repeated max_turns exhaustion of one stage
→ exactly one context-enriched Development retry (bounded failure context)
→ repeated exhaustion of the same stage: one bounded automatic
  structural split (§8.6)
→ valid split applied: lifecycle continues from the fresh slice-1
  incarnation
→ invalid / semantic / stale split, or proposer failure:
  HUMAN_REQUIRED(development_blocked)

persistent plan + premature task_complete
→ downgrade to stage_complete
→ continue with the next dependency-ready plan stage

persistent plan + verification failure
→ retry the same plan stage in a fresh Development session
→ inject Previous Stage Failure Context
→ optionally include non-authoritative human diagnosis
→ block after max_attempts

all persistent plan stages completed + stage_complete
→ fresh-session completion audit
→ task_complete only after broad final verification
```

## 10. Regression expectations

Tests should cover:

- Marker text without structured JSON does not complete a stage.
- Valid structured JSON without Marker text does complete a stage.
- Stale JSON and wrong `stage_number` are rejected.
- `task_complete` with `human_request` is rejected.
- JSON `human_request` enters `waiting_input` even when HANDOFF says `None`.
- HANDOFF decision text is ignored when JSON uses `human_request: null`.
- A valid result written before `max_turns` is accepted without recovery.
- Persistent-plan structured finalizer uses a fresh session and omits `--resume`; controller code persists accepted finalizer artifacts relative to the required stage snapshot.
- `task_complete` with `verification.passed: false` is rejected.
- Runtime status records active call attempts and child-process liveness before the call completes.
- PLAN.json rejects unordered IDs, future dependencies, unknown fields, and task-ID mismatch.
- The orchestrator owns plan runtime state and restores unauthorized model edits.
- Premature `task_complete` cannot skip pending plan stages.
- Exhausted plans trigger a fresh completion audit in continuous and resume flows.
- Completion audits restore the immutable plan snapshot and do not consume `max_stages`.
- Bootstrap PLANs beyond 30 stages are accepted up to the 999-stage namespace bound.
- Planning-only bootstrap never invokes Development; `--continuous` stops at the initial PLAN approval gate; a resume before approval cannot start `stage-001`.
- Approval binds the exact PLAN revision and content fingerprint; PLAN mutation after review fails closed; approval alone never starts Development; a later resume starts `stage-001`.
- Invalid `execution_policy` values are rejected; the approved Development max-turn fuse reaches every Development attempt and is untouched by retries, recovery, and splits; Planning/Finalizer/Audit keep separate Controller budgets.
- The first max_turns-family recovery exhaustion authorizes exactly one context-enriched retry; a second exhaustion of the same stage routes to the structural split path, never a second reroute.
- Repeated max_turns exhaustion can produce a valid automatic split; acceptance, verification, repair coverage, dependencies, provenance, and completed stages can never be weakened; semantic/rewording proposals fail closed to HUMAN_REQUIRED(development_blocked).
- Stale, replayed, malformed, and crash-interrupted splits stay safe and idempotent; the three-attempt hard budget and the split-loop/lifetime bounds hold through the split path.
- Normal Phase B interactions remain fresh; a preflight-rejected candidate may resume only its own unchanged-state session for bounded protocol correction, while parsing/invocation failures remain fresh and no rejected action becomes authoritative.
