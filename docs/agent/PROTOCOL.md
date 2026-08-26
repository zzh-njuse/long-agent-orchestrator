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

When `autonomous-start` uses `--persistent-plan`, Claude must create:

```text
docs/agent/PLAN.json
```

before editing implementation files in the first stage. Claude owns the
technical decomposition: ordered stage IDs, objectives, dependencies,
acceptance criteria, and verification commands. The user does not need to
manually split the task.

Stage IDs must be contiguous (`stage-001`, `stage-002`, ...), and dependencies
may reference only earlier stages. The plan must include integration and final
verification work.

Two distinct capacity bounds apply. The initial model-authored bootstrap
decomposition is limited to 30 stages (`MAX_BOOTSTRAP_PLAN_STAGES`); a larger
bootstrap PLAN is rejected even though the PLAN document itself represents up
to 999 stages (`MAX_PLAN_STAGES`, the exact size of the three-digit
`stage-[0-9]{3}` ID namespace). The persistent PLAN may grow beyond the
bootstrap bound over its lifetime only through Controller-mediated paths that
require explicit human approval — human-approved PLAN revisions (including
bounded multi-slice decomposition of an exhausted final stage) and Task Audit
repair-stage appends — and never beyond the lifetime bound.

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
  construction. `HUMAN_REQUIRED(development_blocked)` therefore always means
  the logical stage's Controller-owned Development budget is exhausted.
- The supported way to obtain more Development on an exhausted logical stage
  is an explicit human-approved PLAN revision: the replacement stage is a
  fresh incarnation reset to `attempts = 0` / `max_attempts = 3`, and no old
  stage is mutated past its budget.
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

- active call kind (`development` or `finalizer`);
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
