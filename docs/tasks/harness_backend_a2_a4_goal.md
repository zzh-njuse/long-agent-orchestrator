/goal Complete Stages A2, A3, and A4 of the frozen HarnessBackend implementation plan in this repository. The goal is achieved only when the active Claude execution path runs through the neutral Backend port with behavior equivalence, persisted Backend resume identity and idempotent attempt replay are backward compatible, ScriptedBackend and shared conformance tests prove the contract, the import boundary is mechanically enforced, all three checkpoint commits exist, the final quality gates pass, the documented capability status is exact, and the working tree is clean.

Work autonomously until the whole condition above is satisfied. This is one long
goal with three ordered implementation checkpoints, not three unrelated tasks.
After any ordinary response or context compaction, inspect the repository and
continue from the first unmet checkpoint. Do not declare success because code
looks plausible; tests and the repository state are the completion authority.

## Authority and required reading

Before editing, read these files completely and treat them as normative:

1. `AGENTS.md`
2. `docs/architecture/ADR-0001-harness-backend-boundary.md`
3. `docs/architecture/harness-backend-coupling-inventory.md`
4. `docs/tasks/harness_backend_a1_a4_implementation_plan.md`
5. `docs/architecture/harness-neutral-task-pack-roadmap.md`

A1 is the accepted baseline commit `6bc1055`. Confirm it is an ancestor of HEAD
and that `git status --short` is empty before implementation. The commit that
adds this goal file may be newer and is not part of runtime implementation.
If the starting tree is dirty, stop and report the exact files instead of
overwriting unrelated work.

The frozen plan and ADR win over guesses. If code evidence exposes a genuine
contradiction that cannot be resolved without changing a frozen public contract,
stop with a narrow evidence-backed blocker. Do not silently redesign the port.

## Global execution rules

- Do not launch subagents, background agents, or broad duplicate research.
- Do not invoke this repository's autonomous runtime against itself.
- Do not touch `/home/agent/.local/state/long-agent-orchestrator`, the R2 target
  repository, user task state, external services, or network resources.
- Do not implement Task Pack SDK, Fault Lab beyond A4 contract fixtures, a
  second real Harness, direct model-provider calls, async conversion, or new
  user-facing Backend selection. Those are later tracks.
- Preserve existing CLI flags, prompts, artifact names and formats, retry timing,
  timeout/kill behavior, recovery routing, verification authority, human
  authority, budget behavior, and old archive loading unless A3 explicitly adds
  the frozen fail-closed compatibility error.
- Prefer mechanical moves plus compatibility shims over rewrites. Do not weaken
  tests, broaden import-guard exemptions, or change expected behavior merely to
  make a new abstraction pass.
- One `HarnessBackend.invoke` is one Backend execution attempt. For Claude this
  is one CLI process execution; provider/harness-internal `api_retry` events may
  occur inside it and do not increment `attempt_ordinal`. Controller-launched
  retries keep a stable `invocation_id` and increment `attempt_ordinal`.
- The Controller owns budget admission, Controller-level retry scheduling,
  cumulative accounting, and replay deduplication. Each real returned `Usage`
  is recorded once. A pre-launch budget or capability refusal records no usage.
- Do not rewrite history, reset, amend, force, or squash. Create a checkpoint
  commit only after that stage's focused tests and full gate pass.

## Checkpoint A2 — ClaudeBackend behind the neutral port

Implement plan section 2 completely, including:

- `backends/claude/` adapter internals and `backends/registry.py` as the only
  concrete-adapter composition root;
- normalized request/outcome, failure, usage, artifact, event, cancellation,
  capability, session-ref, structured-output, and environment-probe mappings;
- a neutral Controller-side invoker around `HarnessBackend` that owns budget and
  Controller-level retry behavior;
- migration of both autonomous and legacy consumers to neutral port-side types;
- behavior-equivalent Claude argv, streaming policy inputs, process monitoring,
  timeout/session recovery, logging, permissions, effort, failure precedence,
  usage and artifacts;
- narrow compatibility exports only where required during migration.

Add `tests/test_claude_backend_port.py` and any focused equivalence tests needed
by couplings C1-C5, C7-C12, and C14. Run every A2 focused test named in the plan,
then run the full quality gate in this exact order:

1. `uv run pytest -q`
2. `uv run ruff check .`
3. `uv run mypy src`
4. `git diff --check`

When green, update the A1-A4 plan and append one factual work-log row marking
A2 implemented and validated, without claiming A3/A4. Commit the complete A2
checkpoint as:

`refactor: route Claude execution through backend port`

Then continue immediately to A3 in the same goal.

## Checkpoint A3 — durable identity, compatibility and replay

Implement plan section 3 completely, including:

- additive `backend_id`, `opaque_session_ref`, and
  `backend_contract_version` persistence with legacy defaults;
- neutral pre-invocation resume guard and deterministic
  `BackendCompatibilityError` for unknown Backends or future contract versions;
- byte-identical persisted state on compatibility refusal, with no invocation,
  partial state write, invented lifecycle transition, or reused HUMAN_REQUIRED
  reason;
- persistence of `(invocation_id, attempt_ordinal)` before the attempt and
  idempotent application of duplicate terminal delivery;
- accounting that counts distinct Controller-visible attempts but applies an
  identical terminal replay only once.

Add `tests/test_backend_resume_guard.py`,
`tests/test_invocation_idempotent_replay.py`, and the exact legacy v1/v2/archive
coverage required by the plan. Run all A3 focused tests named there, then the
same four-command full gate. When green, update the plan and append one factual
work-log row marking A3 implemented and validated, without claiming A4. Commit:

`feat: persist backend resume identity and replay state`

Then continue immediately to A4 in the same goal.

## Checkpoint A4 — offline conformance and enforced boundary

Implement plan section 4 completely, including:

- deterministic offline `ScriptedBackend` covering success, normalized failure,
  cancellation, event order, unsupported capability and duplicate delivery;
- one shared contract assertion set executed against ClaudeBackend and
  ScriptedBackend, with deterministic fixtures under
  `tests/fixtures/backends/`;
- an AST-based import guard with exactly the frozen allowlist: concrete Claude
  adapter imports only inside `backends/claude/` and
  `backends/registry.py`; core has no imports of the legacy Claude runner modules
  or `backends.claude.*`;
- removal of temporary migration shims only where the frozen compatibility
  surface permits it;
- README capability status stating exactly one real Backend plus one scripted
  offline Backend, and explicitly not claiming cross-Harness validation;
- final status updates in the A1-A4 plan, roadmap and append-only follow-up log.

Run both shared contract suites and the import guard first, then the exact full
gate. When green, commit:

`test: add backend conformance harness and import guard`

## Final completion audit

After A4 commit, independently verify all of the following before allowing the
goal to complete:

- the three named checkpoint commits are descendants of the starting goal-file
  commit and each stage was green before its commit;
- `git status --short` is empty;
- `uv run pytest -q` passes;
- `uv run ruff check .` passes;
- `uv run mypy src` passes;
- `git diff --check HEAD^` and `git diff --check 6bc1055..HEAD` pass;
- shared contract tests run against both Backends in one invocation;
- import guard passes and its allowlist is not broader than the ADR;
- a legacy state fixture missing all three Backend fields loads with Claude/v0
  defaults;
- incompatible resume leaves the tested state file byte-identical;
- duplicate terminal replay cannot double-apply state or Usage;
- existing fake-Claude suites still prove observable Claude behavior;
- documentation distinguishes implemented, validated and planned, and does not
  claim a second real Harness, Task Pack SDK, or cross-Harness compatibility.

If a checkpoint commit was created and a later check fails, fix forward in a
small additional commit; do not amend or reset. The final response must report:
the checkpoint and fix-forward commit hashes; focused and full gate results;
the exact final test count; the import-boundary result; legacy/resume/replay
evidence; every changed file grouped by A2/A3/A4; deliberate compatibility shims
that remain; any documented semantic loss; and the final clean
`git status --short`. Do not report completion while any required item is absent.
