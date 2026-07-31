# long-agent-orchestrator

A durable wrapper for running long-lived Claude Code tasks with explicit state,
stage handoff, recovery, and human-decision support.

The design is intentionally thin:

- Claude Code owns planning, coding, testing, and reflection.
- The Python wrapper owns process reliability, persistence, logs, permissions,
  stage boundaries, recovery, and Git safety.
- Normal stage transitions start a fresh Claude session.
- Interrupted or incomplete stages use one independent fresh-session finalizer; the orchestrator never resumes a maxed-out development session for automatic recovery.

## Requirements

- Python 3.12+
- `uv`
- Claude Code CLI available as `claude`
- A Git repository for the target task

Install dependencies:

```bash
uv sync
```

The package exposes both `long-agent` and `long-agent-orchestrator`.

## Quick start

Start an autonomous task:

```bash
uv run long-agent autonomous-start \
  --task-id example-task \
  --repository /path/to/repository \
  --description "Implement the requested change and verify it." \
  --persistent-plan \
  --context-guard \
  --continuous \
  --max-stages 20 \
  --max-turns 40
```

Inspect status:

```bash
uv run long-agent autonomous-status \
  --task-id example-task
```

Resume a paused or waiting task:

```bash
uv run long-agent autonomous-resume \
  --task-id example-task \
  --continuous
```

Answer a pending human decision:

```bash
uv run long-agent autonomous-answer \
  --task-id example-task \
  --message "Proceed with the recommended option."
```

Use `--state-root` on each command when task state should live somewhere other
than the default user state directory.

## Persistent autonomous plan

For large continuous tasks, pass `--persistent-plan`. The first Claude session
creates `docs/agent/PLAN.json` before implementation and chooses the complete
technical decomposition itself. The user does not manually split the task.

The outer orchestrator then owns plan runtime state:

```text
Claude creates ordered stage definitions
→ orchestrator normalizes all stages to pending
→ orchestrator selects the first dependency-ready stage
→ one fresh Claude session executes that stage
→ verified STAGE_RESULT.json updates PLAN.json
→ repeat until every planned stage is complete
```

Claude may read the plan but cannot pre-complete stages, alter retry counters,
or silently rewrite future stage definitions during a development call. The
orchestrator snapshots and restores the authoritative pre-call plan. A stage
with failed verification is retried up to three times, then becomes blocked.
A premature `task_complete` is downgraded to `stage_complete` while planned
stages remain. When every plan stage is complete but the last development
session returns only `stage_complete`, the orchestrator starts one independent
fresh-session completion audit. That audit checks the original task, full diff,
and broad verification before it may close the task with `task_complete`; it
does not consume the development `--max-stages` allowance.

The feature is opt-in so existing autonomous tasks retain their previous
behavior. Once enabled at `autonomous-start`, all later resumes use the
persisted plan automatically.

## Stage protocol

Each Claude invocation represents at most one development stage.

Before ending an invocation, Claude must update:

- `docs/agent/HANDOFF.md`
- `docs/agent/DECISIONS.md`
- `docs/agent/STAGE_RESULT.json`

`STAGE_RESULT.json` is the only authoritative source for:

- `stage_complete`
- `task_complete`
- structured verification results
- human-input requests

Claude response markers are retained only for compatibility and readability.
They do not drive state transitions.

`HANDOFF.md` remains a human-readable handoff record. Its `Human decision`
section does not control whether the orchestrator enters `waiting_input`.

See [docs/agent/PROTOCOL.md](docs/agent/PROTOCOL.md) for the complete contract.

## Runtime behavior

A successful stage follows this order:

```text
take HANDOFF and STAGE_RESULT snapshots
→ invoke Claude
→ validate the updated STAGE_RESULT.json
→ update persistent task state
→ validate HANDOFF.md and DECISIONS.md
→ create pending human input when human_request is present
→ start a fresh session for the next normal stage
```

For `max_turns` and incomplete structured handoff:

- If the development invocation already produced a new valid
  `STAGE_RESULT.json`, that result is accepted.
- Otherwise, the orchestrator starts one independent finalizer in a fresh
  Claude session. The finalizer inspects the existing diff, runs verification,
  updates handoff documents, and writes `STAGE_RESULT.json`; it does not begin
  another development stage.
- In continuous mode, the same finalizer path also repairs a missing or invalid
  structured result and an invalid human-readable handoff.
- A second incomplete finalizer pauses the task and clears the resumable
  session, so a later manual resume starts fresh.

While a Claude call is running, `autonomous-status` persists and displays the
call kind, call-attempt sequence, child PID, process liveness, start time, and
runtime. Completed-call counters remain separate from started-call counters.

### Environment capability refresh

Before each logical Claude invocation, the orchestrator probes the currently
configured MCP servers with `claude mcp list`. It also reads only the
`permissions.allow` rules from `~/.claude/settings.json` to determine whether
each observed server is available for non-interactive use.

The resulting snapshot contains only sanitized server names, connection
statuses, and permission statuses. MCP URLs, headers, tokens, API keys, and the
original settings content are not persisted.

The orchestrator stores both the current and previous capability snapshots in
`autonomous-state.json` and injects a concise capability block into every
development, recovery, finalizer, and completion-audit prompt. When a capability
changes, such as `needs_auth` becoming `connected`, Claude is explicitly told
to reconsider stale conclusions that external research is unavailable.

Capability probing is advisory and fail-open. A failed, timed-out, or unknown
probe does not pause the task, fail the current stage, or prove that an external
source is unavailable.

## External context guard

For the NVIDIA shim route, pass `--context-guard` to observe the existing
NDJSON request metrics file without changing Claude Code prompts, tools, or
internal context behavior:

```bash
uv run long-agent autonomous-start \
  ... \
  --context-guard \
  --context-metrics-file ~/.local/share/nvidia-model-shim/request-metrics.ndjson \
  --context-warning-bytes 400000 \
  --context-hard-limit-bytes 520000 \
  --context-poll-seconds 2
```

The values are serialized HTTP request-body bytes, not token counts. The guard
ignores historical metrics that existed before the Claude process started. New
requests above the warning threshold change task health to `context_warning`.
At the hard limit, the outer runner terminates the current Claude process group,
records `context_limit`, and starts the same one-time fresh-session finalizer
used for `max_turns`. A provider-side context-length error is classified into
the same recovery path even when it arrives before the metrics poll catches the
request.

Settings persist in `autonomous-state.json`. `autonomous-resume` keeps them by
default and accepts `--context-guard`, `--no-context-guard`, or explicit
threshold overrides. `autonomous-status` reports the latest request size,
model, guard level, and total automatic context rotations. The metrics file
should be dedicated to this routed workload while the guard is enabled; a
shared file cannot reliably distinguish unrelated concurrent requests that use
the same model.

## Important files

Repository-local stage files:

```text
docs/agent/TASK.md
docs/agent/PLAN.json              # with --persistent-plan
docs/agent/HANDOFF.md
docs/agent/DECISIONS.md
docs/agent/STAGE_RESULT.json
```

Task-runtime files are stored under the configured state root and include
persistent state, logs, snapshots, human-input files, and lock files.

## Testing

```bash
uv run pytest
git diff --check
```

## Safety boundaries

The autonomous prompts prohibit Claude from running:

```text
git commit
git reset
git clean
```

The outer wrapper owns task state and recovery. Required project policy should
remain in checked-in documentation rather than relying only on conversational
memory.

## Autonomous LangGraph migration

The Autonomous continuous control loop is orchestrated by LangGraph with
SQLite checkpoints and injectable runtime action handlers.

See
[Autonomous LangGraph 迁移设计与运行手册](docs/autonomous-langgraph-migration.md)
for the architecture, migration history, validation strategy, and merge
checklist.
