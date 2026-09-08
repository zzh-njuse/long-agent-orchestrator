# long-agent-orchestrator

See [the documentation map](docs/README.md) for current contracts and roadmap status.

A durable wrapper for running long-lived Claude Code tasks with explicit state,
stage handoff, recovery, and human-decision support.

The design keeps authority boundaries explicit:

- A planning-only model invocation proposes the initial persistent PLAN and
  its unified Development turn fuse; it cannot edit implementation files.
- The human approves the exact PLAN revision and content fingerprint before
  Development may begin.
- Development Claude owns implementation, repository inspection, and
  exploratory local checks inside the current approved development stage.
- The orchestrator-owned external verifier is authoritative for configured
  persistent-plan verification commands and their pass/fail evidence.
- The persistent-plan structured finalizer independently judges current-stage
  acceptance from repository evidence and verifier results.
- The structured finalizer is read-only with respect to product implementation;
  controller code persists its HANDOFF.md and STAGE_RESULT.json output.
- The Python wrapper owns process reliability, persistence, logs, permissions,
  stage boundaries, authoritative verification, recovery, PLAN advancement,
  and Git safety.
- Normal stage transitions start a fresh Claude session.
- An interrupted development session may be resumed only under the bounded
  timeout-session recovery rules; maxed-out sessions are not blindly resumed.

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

Start a persistent-plan autonomous task:

```bash
uv run long-agent autonomous-start \
  --task-id example-task \
  --repository /path/to/repository \
  --description "Implement the requested change and verify it." \
  --persistent-plan \
  --context-guard \
  --max-stages 20
```

This start is planning-only. It persists `docs/agent/PLAN.json`, including the
model-recommended `execution_policy.development_max_turns`, and returns at the
blocking initial PLAN approval gate without starting `stage-001`.

Inspect the status and review the complete PLAN:

```bash
uv run long-agent autonomous-status \
  --task-id example-task
```

Approve the exact reviewed PLAN, then explicitly resume Development:

```bash
uv run long-agent autonomous-answer \
  --task-id example-task \
  --message approve

uv run long-agent autonomous-resume \
  --task-id example-task \
  --continuous
```

Use `--message revise` with concrete feedback to run another planning-only
round, or `--message reject` to block the task. Approval never starts
Development by itself.

One `autonomous-resume` continues across every mechanically-known phase
boundary — Stage → Stage, plan exhaustion → Completion Audit, Audit →
committed repair stages, Repair → re-Audit, bounded recovery — until a
true operator boundary (human decision, hard budget, nonrecoverable
state, or completion). Passing `--continuous` additionally makes the
invocation wait inline (up to `--human-wait-minutes`) for an unresolved
timeout-eligible human decision; it never auto-approves PLAN input.

For legacy tasks, `--max-turns` remains the Development fuse. A current
persistent PLAN instead uses its reviewed `execution_policy`; an explicit
`autonomous-resume --max-turns N` is the narrow operator override. See
`docs/autonomous-lifecycle.md` for the full contract.

Use `--state-root` on each command when task state should live somewhere other
than the default user state directory.

## Persistent autonomous plan

For large continuous tasks, pass `--persistent-plan`. A dedicated read-only
planning invocation proposes `docs/agent/PLAN.json` before implementation:
the complete technical decomposition plus one unified
`execution_policy.development_max_turns` runaway fuse. There is no arbitrary
30-stage bootstrap cap; the technical PLAN namespace limit is 999 stages.

The outer orchestrator then owns plan runtime state:

```text
planning-only model proposes ordered stages + Development fuse
→ Controller validates commands and normalizes runtime fields
→ blocking human review freezes the exact revision + content fingerprint
→ a later explicit autonomous-resume selects stage-001
→ one fresh Development session executes that stage
→ verified STAGE_RESULT.json updates PLAN.json
→ repeat until every planned stage is complete
```

Claude may read the plan but cannot pre-complete stages, alter retry counters,
or silently rewrite future stage definitions during a development call. The
orchestrator snapshots and restores the authoritative pre-call plan. A stage
has a hard three-attempt Development budget. Exact `max_turns` exhaustion
first receives one bounded context-enriched retry; repeated exhaustion may
apply one mechanically validated structural split of only that stage. Invalid
or semantic split proposals fail closed for human review. Other eligible
failed verification retries remain bounded by the same stage budget.
A premature `task_complete` is downgraded to `stage_complete` while planned
stages remain. When every plan stage is complete but the last development
session returns only `stage_complete`, the orchestrator starts one independent
fresh-session completion audit. That audit checks the original task, full diff,
and broad verification before it may close the task with `task_complete`; it
does not consume the development `--max-stages` allowance.

The feature is opt-in so existing autonomous tasks retain their previous
behavior. Once enabled at `autonomous-start`, all later resumes use the
persisted plan automatically.

## vNext authoritative-requirement start

`autonomous-start` distinguishes two start modes:

- **Legacy start** (no `--requirement-file`): a valid `task_complete`
  STAGE_RESULT may still represent whole-task completion, as above.
- **vNext authoritative-requirement start**
  (`--requirement-file REPO_RELATIVE_PATH`, repeatable): the human operator
  explicitly declares authoritative Requirement Markdown files. Before
  Development begins, the Controller validates the Requirement Contract,
  creates an immutable Requirement Revision (`REQREV-000001`), and
  explicitly activates it, bound to the task runtime directory. Any
  validation failure stops the start before any Claude invocation.

Under an active Requirement Revision, `PLAN_COMPLETE != TASK_COMPLETE`.
Development and structured-finalizer `task_complete` claims are
PLAN-completion candidates only: they never set the task status to
`completed`. The only legal completion chain is:

```text
PLAN_COMPLETE
→ Task Audit
→ Requirement State
→ Verified Gate
→ Controller Completion Authority
→ TASK_COMPLETE
```

A task without an explicitly activated revision keeps legacy semantics; the
active revision is always read from the explicit pointer and is never
inferred from revision numbers or file timestamps.

## Task Audit Phase B correction sessions

Normal Phase B turns are independent fresh sessions. After an accepted turn is
committed, the Controller rebuilds authoritative context before the next fresh
turn.

One narrow exception prevents expensive audit work from being discarded: when
Controller preflight rejects a candidate atomically before any PBTXN, Check,
EXEC, Evidence, or Check Result write, the bounded protocol-correction attempt
resumes that rejected Auditor session with structured validator feedback.
Authoritative state is unchanged and the candidate remains rejected. The
durable protocol-correction budget still applies; a rejected correction does
not consume the separate committed-turn interaction limit. Invocation/protocol
failures without a parsed candidate remain fresh-session corrections.

## Stage protocol

Each normal Development Claude invocation represents at most one development stage.

Before ending a normal Development Claude invocation, Claude must update:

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

A normal persistent-plan development stage follows this order:

    take stage document and STAGE_RESULT snapshots
    -> invoke Development Claude
    -> parse the newly written STAGE_RESULT.json
    -> run orchestrator-owned external verification
    -> validate stage outcome and HANDOFF
    -> apply accepted PLAN progress
    -> create pending human input when requested
    -> start a fresh session only for the next normal stage

Development-authored verification claims are not authoritative for configured
persistent-plan verification commands. External verifier results are the
authoritative command facts.

When Development Claude ends without a trustworthy result:

- a valid STAGE_RESULT written before interruption may still be evaluated;
- persistent-plan recovery may invoke one fresh structured finalizer;
- the external verifier runs verification commands;
- the structured finalizer reviews repository and verifier evidence;
- the structured finalizer does not modify product implementation;
- controller code persists accepted finalizer HANDOFF and STAGE_RESULT output;
- finalizer failure does not recursively start another finalizer;
- for exact `max_turns` only, recovery exhaustion may authorize one
  context-enriched Development retry and then one bounded structural split,
  provided the hard stage-attempt budget still has room.

idle_timeout and overall process timeout have one additional bounded option.
When the interrupted Development Claude session is preserved and eligible, a
later autonomous-resume may resume that same session at most once for the same
PLAN stage.

This same-session timeout recovery does not apply to max_turns or context_limit.

While a Claude call is running, autonomous-status records the active call kind,
call attempt, child PID, liveness, start time, and runtime. Completed calls and
started calls remain separate counters.

## Failed-stage retry and human intervention

Persistent-plan failures are not retried as evidence-free fresh attempts.

For an eligible failed current-stage retry, the orchestrator injects a bounded
Previous Stage Failure Context. Depending on available evidence, this includes:

- the previous stage result;
- controller or finalizer diagnosis;
- persisted verifier stage/status/pass state;
- verification command status and exit code;
- bounded stdout/stderr evidence.

An operator may additionally provide:

    --human-diagnosis <text>

Human diagnosis is explicitly non-authoritative. Development Claude must verify
it against repository state, PLAN acceptance criteria, and external verifier
evidence. Human diagnosis cannot override authoritative verifier facts.

If the human has already repaired the failed current PLAN stage, use:

    --reverify-current-stage

instead of starting another Development Claude call.

Explicit re-verification follows this control flow:

    save fresh TASK/HANDOFF/DECISIONS snapshot
    -> run current PLAN stage external verifier
    -> run structured finalizer
    -> validate handoff
    -> apply accepted PLAN progress

Development Claude is deliberately skipped.

Explicit re-verification does not consume normal recovery-attempt accounting.
It is available only for eligible failed or incomplete persistent-plan stages.
Its eligibility includes handoff_invalid, but this does not change ordinary
autonomous-resume routing.

--human-diagnosis may accompany explicit re-verification and remains
non-authoritative.

The authority model is:

    Human diagnosis
        optional evidence or hint

    Development Claude
        repository modification

    External verifier
        authoritative test facts

    Structured finalizer
        current-stage acceptance judgment

    Orchestrator
        persistent state and PLAN advancement

## Stage snapshots and handoff validation

Before a normal development stage, the orchestrator saves a snapshot of the
stage-controlled documents used by later handoff validation.

The same snapshot is required when Development Claude is intentionally skipped
by --reverify-current-stage. Re-verification therefore creates a fresh snapshot
before running the verifier and structured finalizer.

A missing snapshot is a control-plane validation failure. It is not evidence
that product verification failed.

## Claude effort and large prompts

Autonomous tasks persist a Claude effort setting.

Supported values are:

    low
    medium
    high
    xhigh
    max

New autonomous tasks default to max. autonomous-resume reuses the persisted
setting unless --effort explicitly overrides it.

Large Claude prompts are streamed through stdin after the internal prompt-size
threshold is reached instead of being placed directly on the process command
line. This avoids operating-system command-line length failures without
changing prompt semantics.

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

Pass `--context-guard` to observe context pressure without changing prompts,
tools, or the Harness's internal context behavior.

By default the guard uses provider-reported per-request usage from the active
model stream. Its token estimate is input + cache-read + cache-creation tokens;
the defaults assume a 200,000-token context window, warn at 140,000 (70%), and
stop at 170,000 (85%). Scale all three token settings together for a different
model window.

An explicitly configured `--context-metrics-file` switches to the optional
shim-byte source:

```bash
uv run long-agent autonomous-start \
  ... \
  --context-guard \
  --context-metrics-file ~/.local/share/nvidia-model-shim/request-metrics.ndjson \
  --context-warning-bytes 400000 \
  --context-hard-limit-bytes 520000 \
  --context-poll-seconds 2
```

Shim thresholds are serialized request-body bytes, not token counts, and the
file should be dedicated to this task because its records have no per-client
task identity. Both sources ignore historical data from before the active call.
At the hard threshold the runner records `context_limit`; persistent-plan
recovery uses a fresh structured finalizer rather than resuming the interrupted
Development session. Provider context-length errors enter the same path.

Settings persist in `autonomous-state.json`. `autonomous-resume` keeps them by
default and accepts `--context-guard`, `--no-context-guard`, and explicit
threshold overrides. `autonomous-status` reports the selected source and its
matching token or byte telemetry.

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

## Backend port capability status

Execution runs behind the harness-neutral `HarnessBackend` port
(ADR-0001, `docs/architecture/ADR-0001-harness-backend-boundary.md`):

| Capability | Status |
|---|---|
| Neutral port contract and normalized types | implemented |
| Real Backends currently | **1** (Claude, via `backends/claude/`) |
| Scripted offline Backend (contract tests) | **1** (`backends/scripted.py`) |
| Shared Claude/Scripted contract suite + static import guard | implemented and validated offline |
| Cross-Harness compatibility | **not claimed** — validated only as offline contract conformance; a second real Harness is future work |

Claude is the default execution adapter, not an architectural
assumption: Controller policy, recovery routing, budgets, and state are
provider-blind, and a static import guard enforces that no core module
imports the concrete adapter outside the single registry composition
root.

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
