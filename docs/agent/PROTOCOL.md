# Structured Stage Protocol

This document defines the contract between Claude Code and the outer
orchestrator for autonomous long-running tasks.

## 1. Sources of truth

`docs/agent/STAGE_RESULT.json` is authoritative for machine state.

It alone determines:

- whether the current stage completed;
- whether the entire task completed;
- whether verification passed;
- whether a human decision is required.

`docs/agent/HANDOFF.md` and `docs/agent/DECISIONS.md` remain required,
human-readable records. They are validated, but they do not override the
structured result.

Claude response markers such as:

```text
<LONG_AGENT_STAGE_COMPLETE>
<LONG_AGENT_TASK_COMPLETE>
```

are compatibility output only. They must not be used to infer state.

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

When Claude ends because of `max_turns`, the orchestrator first checks whether
that invocation already wrote a new valid structured result.

If yes:

```text
accept STAGE_RESULT.json
→ validate handoff
→ continue normally
```

If no:

```text
start one fresh Claude finalizer session
→ inspect the current diff and persisted task documents
→ run relevant verification
→ update HANDOFF.md and DECISIONS.md
→ require a newly updated STAGE_RESULT.json
```

The finalizer receives a smaller turn limit, is not passed `--resume`, and may
not broaden scope or start the next development stage. It may make only small,
directly necessary corrections for verification or truthful handoff. Failed
verification may be recorded as `stage_complete` with
`verification.passed: false`; it may never be reported as `task_complete`.

In continuous mode, one finalizer attempt is also available when a normal
Claude call returns without a valid updated `STAGE_RESULT.json`, or when the
human-readable handoff fails validation. If the finalizer is incomplete or
fails, the task pauses and the finalizer session is not retained for resume.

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

When enabled explicitly with `--context-guard`, the orchestrator tails the
shim request-metrics NDJSON file while Claude Code runs. It reads only records
appended after the current call began. This mechanism is outside Claude Code:
it does not replace the system prompt, remove tools, summarize messages, or
change the model's internal context management.

The persisted settings are:

```text
context_metrics_file
context_warning_bytes
context_hard_limit_bytes
context_poll_seconds
```

Thresholds are raw serialized request-body bytes and must not be presented as
exact token counts. At the warning threshold, status health becomes
`context_warning`. At the hard limit, the outer runner terminates the current
Claude process group and records `context_limit`. If the interrupted call had
already written a valid new `STAGE_RESULT.json`, that result is accepted.
Otherwise, the orchestrator starts one independent fresh-session finalizer for
the same stage. The interrupted development session is never resumed
automatically.

Provider responses containing recognized context-overflow messages, including
maximum input-length and prompt-length errors, are also classified as
`context_limit` and use the same finalizer path. A finalizer that itself cannot
produce a trustworthy handoff pauses the task rather than recursively spawning
more finalizers.

`autonomous-status` exposes the latest observed request timestamp, model, body
size, message bytes, tool bytes, guard level, trigger time, and rotation count.
The latest completed metric remains available after rotation, while the active
guard level is cleared when the child process ends. Because the current shim
metrics format has no per-client task identifier, the guarded task should use a
dedicated metrics stream; unrelated concurrent requests in the same file may
not be distinguishable.

## 9. State transition summary

```text
valid stage_complete + no human_request
→ paused/handoff_ready
→ fresh session for next stage

valid stage_complete + human_request
→ waiting_input

valid task_complete
→ completed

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
→ retry the same plan stage in a fresh session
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
- Finalizer must use a fresh session, omit `--resume`, and update JSON relative to a fresh snapshot.
- `task_complete` with `verification.passed: false` is rejected.
- Runtime status records active call attempts and child-process liveness before the call completes.
- PLAN.json rejects unordered IDs, future dependencies, unknown fields, and task-ID mismatch.
- The orchestrator owns plan runtime state and restores unauthorized model edits.
- Premature `task_complete` cannot skip pending plan stages.
- Exhausted plans trigger a fresh completion audit in continuous and resume flows.
- Completion audits restore the immutable plan snapshot and do not consume `max_stages`.
