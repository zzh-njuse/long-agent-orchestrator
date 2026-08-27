# Harness Backend Coupling Inventory (Track A0)

Status: **A0 evidence record — inventory only, no runtime change**
Date: 2026-08-27
Branch/HEAD: `refactor/vnext-architecture-compliance-qwen38` @ `b64cf3a`
Companion documents: `ADR-0001-harness-backend-boundary.md`,
`docs/tasks/harness_backend_a1_a4_implementation_plan.md`

## 1. Method and scope

Every production file under `src/long_agent_orchestrator/` whose text matches
`claude|anthropic|modelarts` (case-insensitive) was inspected and classified. That set is
42 of 147 production modules. Files with zero matches were spot-checked for
provider-specific behavior without provider names (e.g.
`verification_failure_diagnoser.py`, whose `allowed_tools=("Read", "Glob", "Grep")`
hard-codes Claude Code tool names). Classification distinguishes:

- **architectural** — runtime behavior or a typed/imported contract that a second
  Harness could not satisfy without this repository's Claude-specific code;
- **compatibility naming** — a provider-named symbol whose semantics are neutral
  (rename is safe, behavior is not provider-bound);
- **persistence/schema** — provider-named durable state fields;
- **prose-only** — comments/docstrings/help text with no runtime effect;
- **false positive** — same word, unrelated concept.

A raw string count is deliberately not treated as coupling evidence (§7 gives the
counts for reproducibility only).

## 2. Dependency-flow diagram (current, as inspected)

```text
cli.py  (autonomous-start / -resume / -status / -apply-requirements / operator cmds)
  │  _resolve_claude_executable() ── shutil.which("claude") + ~/.local/bin/claude
  │  flags: --claude-executable --effort --max-turns --context-metrics-file ...
  ▼
autonomous_lifecycle / autonomous_graph_handlers / autonomous_graph (LangGraph)
  ▼
autonomous_development_stage / autonomous_recovery / autonomous_completion_audit
  ▔x autonomous_stage_execution.StageExecutionService   (failure-kind contract,
     ▔x session attribution, resume plumbing)
        ▼
        autonomous_invocation.AutonomousInvocationService   (prompt build, probe,
           stream wiring, active-call state, ClaudeRunResult mirroring)
           ├── autonomous_environment_capabilities  ("claude mcp list", allow rules)
           ├── progress_monitor.RuntimeProgressState (Claude/Anthropic event taxonomy)
           ├── context_guard.UsageContextMonitor     (Anthropic usage fields)
           ▼
        autonomous_runtime.AutonomousInvocationContext.create_runner()
           ▼
        budgeted_claude_runner.BudgetedClaudeRunner  (retry, budget, resume chain)
           ▼
        logged_claude_runner.LoggedClaudeRunner  (artifact per call + .events.ndjson)
           ▼
        claude_runner.ClaudeRunner  (CLI flags, stream-json, FailureKind, ModelArts)
           ▼
        subprocess: claude -p ...   [THE provider boundary today]

Legacy task-graph pipeline: cli.py → task_launcher/task_graph → task_runtime
(TaskRuntimeContext.runner: BudgetedClaudeRunner) → execution.py / planning.py /
review.py / repository_inspection.py / recovery.py (dict state, claude_session_id)
Structured finalizer: structured_finalizer.py → StageExecutionService (same chain)

Durable state: autonomous_state.py (v1 in-memory) → autonomous_state_v2.py (v2 on
disk) → save/load gates; task_state.py (legacy); checkpoint_serialization.py +
autonomous_graph_store.py (LangGraph sqlite checkpoints revive AutonomousState).
```

All Controller-side consumers reach Claude exclusively through the
`BudgetedClaudeRunner`/`ClaudeRunner` stack; there is no second process-launch path.
That is the seam Track A builds the port around.

## 3. Inventory by layer

Each entry: symbols (file:line in `src/long_agent_orchestrator/`), category,
classification. Later columns (target owner / phase / risk / tests) are summarized in
§4 for architectural couplings only.

### 3.1 Execution adapter core (future `backends/claude/` + neutral types)

| Module | Coupling (symbols, lines) | Category | Classification |
|---|---|---|---|
| `claude_runner.py` | `ClaudeRunner` (232), `executable="claude"` (238), `run()` full CLI assembly: `-p`, `--output-format json\|stream-json` (298-299), `--verbose --include-partial-messages` (307-313), `--resume` (315-317), `--json-schema` (318-328), `--permission-mode` + `_PERMISSION_MODES` (47-52, 330, 403-409), `--allowedTools` (411-417), `--tools` (419-425), `--safe-mode` (427-430), `--add-dir` (432-441), `--max-turns` (300-302), `--effort` (302-304); stdin prompt ≥64 KiB (24, 283-286) | process launch/config | **architectural** |
| `claude_runner.py` | `ClaudeRunResult` (76-100): `session_id`, `num_turns`, `terminal_reason`, `subtype`, `structured_output`, `result`, `errors`, `raw_response`, usage/cost fields (89-93); `success` (102-109); `error_text` (111-140) | final result | **architectural** |
| `claude_runner.py` | `FailureKind` Literal (26-44, 17 values); `failure_kind` property (142-229): context-limit markers (173-181), ModelArts codes `modelarts.81019/81021/81022/81023/81101` → `api_subscription_invalid/api_account_frozen/api_quota_exhausted/api_account_blocked/rate_limited` (185-202), `_RATE_LIMIT_MARKERS`/`_RATE_LIMIT_STATUS_PATTERN` (56-73), terminal-cause-over-denial precedence (207-224), `permission_denials` (222-224) | error/failure | **architectural** (already a normalized vocabulary, but defined on the Claude module) |
| `claude_runner.py` | `_run_stream_json` (777-1074): NDJSON line queue, `type=="result"` capture (889), legacy no-`type` final object (897-903), SIGTERM drain (943-954), `legacy_fragments` rejoin (971-986); `_stream_terminal_reason` (1076-1099) | streaming event | **architectural** |
| `claude_runner.py` | `_terminate_process_group` SIGTERM→SIGKILL (1149-1164); `process_started_callback`/`process_monitor_callback` kill reasons (262-263, 471-477, 526-557, 659-730) | cancellation/lifecycle | **architectural** |
| `logged_claude_runner.py` | `LoggedClaudeRunner` (17) wraps `ClaudeRunner` + `RunLogger`; `.run(...) -> tuple[ClaudeRunResult, Path]` (35-105); pre-allocated event log identity (60-66); metadata `{"effort": ...}` (90-93) | artifact/logging | **architectural** (thin, mechanically portable) |
| `budgeted_claude_runner.py` | `BudgetedRunResult` (28-45); `BudgetedClaudeRunner.__init__(executable="claude", retry_policy=...)` (51-76); `run()` (149-171) full provider-shaped kwargs; transient retry loop re-chains `resume_session_id` from `result.session_id` per attempt (269-283); `_budget_exhausted_outcome` synthesizes `terminal_reason="budget_exhausted"` (87-147) | usage/context + session resume + error | **architectural** |
| `transient_api_retry.py` | `is_transient_api_failure(result: ClaudeRunResult)` (55-81): transient iff `rate_limited` or `api_error`; `_PERMANENT_API_ERROR_MARKERS` (30-46) + 401/403 pattern (48-52) downgrade `api_error`; `TransientApiRetryPolicy` delays (5/15/45 s) (8-27) | error/failure | **architectural** (policy consumes FailureKind) |
| `budget.py` | `BudgetTracker.record(result: ClaudeRunResult)` (47-53) reads `total_cost_usd/input_tokens/output_tokens/duration_seconds`; `BudgetLimits`/`BudgetUsage` USD+token accounting (6-33) | usage/context | mixed: **architectural** typed on `ClaudeRunResult`; accounting semantics neutral |
| `run_logger.py` | `from claude_runner import ClaudeRunResult` (8); `log(result)` (40-73); artifacts `logs/<ts>_<uuid>.json` + `<...>_.events.ndjson` (18-34) | artifact/logging | **architectural** (typed) |
| `effort.py` | `ClaudeEffort = Literal["low","medium","high","xhigh","max"]` (5-11), `CLAUDE_EFFORT_LEVELS` (13), `DEFAULT_CLAUDE_EFFORT="max"` (21), `validate_claude_effort` (24-34) | process launch/config | **architectural** (Claude `--effort` vocabulary) |
| `execution.py` | `execute_step` duck-types `runtime.context.runner` (123-269): `json_schema=EXECUTION_SCHEMA`, `max_turns=40`, `effort="max"` (186-203); `claude_session_id`/`session_generation` bump (211-216); FailureKind strings `"unknown"/"invalid_json"` (137-252) | final result + session identity | **architectural** (legacy pipeline) |
| `task_runtime.py` | `TaskRuntimeContext.runner: BudgetedClaudeRunner` (12) | process launch/config | **architectural** (typed seam for legacy pipeline) |
| `autonomous_runtime.py` | `AutonomousInvocationContext.claude_executable` (72); `create_runner() -> BudgetedClaudeRunner` (87-110); reads `~/.claude/settings.json` allow rules (33, 162); runs `<claude_executable> mcp list` with timeout (171) | process launch/config + session start | **architectural** (the runner factory — primary port insertion point) |
| `timeouts.py` | `READ_ONLY_CLAUDE_TIMEOUT_SECONDS=900` (3), `WRITE_CLAUDE_TIMEOUT_SECONDS=86400` (6) | usage/context | **compatibility naming** (neutral wall-clock caps) |

### 3.2 Autonomous invocation chain

| Module | Coupling | Category | Classification |
|---|---|---|---|
| `autonomous_invocation.py` | `AutonomousInvocationService.run(resume_session_id=None, ...)` (82, 127, 568-608); probe + capability snapshot rotation into state (178-217); prompt composition incl. `render_environment_capabilities_prompt` (257-335); active-call writes `active_resume_session_id`, `active_claude_executable` (272-295, 616-682); `_on_stream_event` → `progress.observe_stream_event` + `context_monitor.observe_usage` (367-389, 604-607); `_process_monitor` returns `"context_guard"` kill reason (391-537); mirrors `ClaudeRunResult` fields into `state.last_call_*` (660-722) | session start/resume + streaming + usage + final result | **architectural** — the single invocation chokepoint |
| `autonomous_stage_execution.py` | `StageExecutionService.run(resume_session_id, is_new_session, call_kind)` (240-243); `_resolve_stage_result_after_run` FailureKind sets `{"max_turns","context_limit","idle_timeout","model_progress_timeout","tool_execution_timeout"}` → fresh-session finalizer handoff (158-221); session attribution `last_{development,finalizer,completion_audit}_session_id` from `outcome.result.session_id` (446-461); transient gate `is_transient_api_failure(...) and num_turns` (605-606); `state.failure_kind="process_error"` (418-421) | session + streaming + error | **architectural** |
| `stage_runner.py` | "One Claude session executes at most ONE development stage" prompt (74); fresh-session finalizer (190, 251); marker parsing "Claude 回复中的 Marker 不参与状态转换" (405-440); `session_generation` bumps only on new session id (577-583) | session identity | **architectural** (session-rotation policy) |
| `structured_finalizer.py` | `STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON="structured_output_retry_exhausted"` mirrors the CLI's inner structured-output retry loop (96-103, 621-624, 645-647); consumes `outcome.result.structured_output`/`failure_kind` (683-710); provider-shaped call with `json_schema`/permission mode/`allowed_tools`/`resume_session_id=None` (917-933); prompt names Claude tools Read/Glob/Grep (392-512) | final result + tool call/result | **architectural** |
| `autonomous_environment_capabilities.py` | `EnvironmentCapabilitySnapshot` (37-43); `_MCP_LINE_RE` parses `claude mcp list` output (46-102); `_normalize_mcp_status` matches Claude CLI status strings (51-76); `permission_status_for_server` implements the `mcp__<server>` allow-rule grammar (105-131); `render_environment_capabilities_prompt` (183-272) | artifact/pre-flight probe | **architectural** — wholly Claude-Code-specific |
| `recovery.py` (legacy) | `resume_session_id=state["claude_session_id"]`, `effort="max"`, write-back of `result.session_id` (234-266); failure-kind mapping (169, 266, 280-292) | session resume + final result | **architectural** (legacy path) |
| `review.py` / `planning.py` | read-only calls with `READ_ONLY_CLAUDE_TIMEOUT_SECONDS`, resume from `state["claude_session_id"]`, write-back session id (review 261-280; planning 144-160) | session resume | **architectural** (legacy path) |
| `repository_inspection.py` | `result.session_id` continuation into `state["claude_session_id"]` (313, 328, 427) | session resume | **architectural** (legacy path) |
| `verification_failure_diagnoser.py` | `allowed_tools=("Read","Glob","Grep")` — Claude Code tool-name vocabulary (recorded in follow-up plan §2.3/D4 constraints) | tool call/result | **architectural** (tool allowlist is provider tool naming) |

### 3.3 Durable state and persistence

| Module | Coupling | Category | Classification |
|---|---|---|---|
| `autonomous_state.py` | fields `claude_session_id` (93), `current_stage_session_id` (114), `interrupted_resume_attempted_stage` (123), `failure_kind` (101), `effort: ClaudeEffort` (97, imports `DEFAULT_CLAUDE_EFFORT` 23-26), active-call telemetry incl. `active_resume_session_id` (168), `active_claude_executable` (169), `last_call_*` (172-187), `last_{development,finalizer,completion_audit}_session_id` (190-192), environment capability fields (197-203), context-guard fields incl. Anthropic-named `latest_request_cache_read_input_tokens`/`cache_creation_input_tokens` (247-274), progress fields `stream_event_sequence`/`active_tool_use_ids` (282-288) | persistence/schema | **architectural** (v1 in-memory model; ~1,150 access sites per follow-up plan N8) |
| `autonomous_state_v2.py` | v2 authoritative on-disk format mirrors the same fields: `InvocationAccountingBlock` (167-202, docstring "Claude 调用记账"), `ContextGuardBlock` (276-300), `ProgressMonitorBlock` (303-312), `StageHandoffBlock.current_stage_session_id` (209); `state_to_v2`/`state_from_v2` round-trip (407-807) | persistence/schema | **architectural** (frozen v2 shape — extension is A3 work) |
| `task_state.py` | `TaskState.claude_session_id` (105), `session_generation` (106), `failure_kind` (111), `BudgetUsageState` (62-70) | persistence/schema | **architectural** (legacy) |
| `audit_protocol_recovery.py` | consolidated reset of `claude_session_id`, `current_stage_session_id`, `active_resume_session_id`, `active_claude_executable`, `failure_kind` (427-441) | persistence/schema | compatibility naming within one helper |
| `autonomous_recovery.py` | session resets `state.claude_session_id/current_stage_session_id = None` at 8 sites (228-474); recoverable FailureKind set `{"max_turns","context_limit","idle_timeout","model_progress_timeout","tool_execution_timeout"}` (118-123); fresh-session finalizer `resume_session_id=None, is_new_session=True, call_kind="finalizer"` (629, 763-765) | session + error | **architectural** (recovery semantics keyed on FailureKind + session rotation) |
| `autonomous_completion_audit.py` | fresh-session audit `resume_session_id=None, is_new_session=True` (156-160); session clears (199-290); `failure_kind` writes `plan_invalid/plan_incomplete` (95-107) | session + error | **architectural** |
| `autonomous_graph_handlers.py` | `claude_executable` parameter + validation (92, 325-459); `autonomous_state.claude_session_id` reset (210-211) | process launch/config | **architectural** (parameter plumbing) |
| `checkpoint.py` | emits FailureKind values `"process_error"` (112), `"unknown"` (262) | error/failure | compatibility naming (vocabulary reuse) |
| `checkpoint_serialization.py` | `CHECKPOINT_SERIALIZER_ALLOWLIST` pins `AutonomousState` revive (45-47) — carries all Claude-named fields through LangGraph checkpoints | persistence/schema | **architectural** (indirect) |
| `autonomous_graph_store.py` | LangGraph checkpoint of `AutonomousState` (no direct Claude symbols) | persistence/schema | indirect only |

### 3.4 Runtime monitoring (Controller-owned policy over Claude event taxonomy)

| Module | Coupling | Category | Classification |
|---|---|---|---|
| `progress_monitor.py` | `classify_stream_event` (115-169) matches Claude Code `system` subtypes (`status=="requesting"`, `task_started`, `task_notification`, `api_retry`) and Anthropic SSE events via `_classify_inner_stream_event` (84-112: `message_start`, `content_block_start` `tool_use`, `content_block_delta` thinking/text/input_json deltas); `_extract_tool_use_id`/`_extract_tool_name` (172-221); `RuntimeProgressState.evaluate_timeouts` → `"model_progress_timeout"`/`"tool_execution_timeout"` (332-359) | streaming event + cancellation | **architectural** — liveness/kill policy is Controller authority, but it parses provider events |
| `context_guard.py` | `extract_context_usage` (152-187) accepts `assistant.message.usage`, wrapped `message_start`, flat `message_start`; rejects cumulative `result` usage (157-159); `_coerce_usage_tokens` reads `input_tokens/cache_read_input_tokens/cache_creation_input_tokens` (129-149); thresholds 200k/70%/85% (36-46); `ContextMetricsMonitor` NDJSON shim tail (261-372) | usage/context monitoring | **architectural** (extraction is provider-bound; thresholds/policy are neutral) |

### 3.5 CLI and user-facing naming

| Location | Coupling | Classification |
|---|---|---|
| `cli.py:484-510` | `_resolve_claude_executable`: `shutil.which("claude")`, `~/.local/bin/claude` fallback, "Claude Code executable was not found" | **architectural** (discovery) |
| `cli.py:6082/6401/6517/6580` | `--claude-executable` flags (start/resume/plan-revise/auditor) | CLI naming — retained compatibility |
| `cli.py:6408-6414, 6524-6531` | `--max-turns`, `--effort` `choices=CLAUDE_EFFORT_LEVELS` | **architectural** (flag maps to provider capability) |
| `cli.py:6154-6272` | `--context-metrics-file` opt-in shim source; token-threshold flags | **architectural** (monitoring source selection) |
| `cli.py:3510-3593, 3891-3940, 4031-4095` | resume semantics: stale-process cleanup clearing `active_claude_executable`; plan-revision resume forces fresh session (`existing.claude_session_id = None`); `resume_session_id = existing.claude_session_id` reuse after timeout | **architectural** (resume policy) |
| `cli.py:352, 1343, 3486, 6272-6606` | status strings `starting_claude`, `Session:` display, command help "Run or resume a persistent Claude Code task" | CLI naming — prose/help |
| `phase_b_access_boundary.py:9-14` | docstring: safe mode, "does not invoke Claude" | prose-only |
| `phase_b_auditor_turn_service.py:11,135` | docstring: fresh structured Claude invocation | prose-only |
| `phase_a_planning_service.py:9,146` | docstring: isolated Claude working directory | prose-only |

### 3.6 Prose-only, compatibility naming, and false positives

| Location | Text | Classification |
|---|---|---|
| `autonomous_plan.py` (4, 63, 79, 285, 566) | "Claude owns the technical decomposition..." | prose-only (authority prose — keep wording until Track B) |
| `autonomous_plan_runtime.py` (118, 577, 843; failure_kind writes 225-934) | "before Claude writes it"; kinds `plan_blocked/plan_invalid/verification_invalid` are orchestrator-defined, not provider kinds | prose + vocabulary reuse |
| `human_input.py:763`, `plan_revision_resolution.py:144`, `requirement_bootstrap.py:20,75`, `phase_b_orchestration_service.py:291`, `cli.py:5273/5311` | "不调用 Claude" / "No Claude call" statements | prose-only (authority assertions) |
| `finalizer_result.py:270`, `finalizer_proposal.py:4-7,177-185`, `repair_plan_semantic_proposal.py:6` | "Claude ``structured_output``" docstrings; `"null"`-sentinel provider tolerance (finalizer_result 303-310; finalizer_proposal 225-243) | prose + **architectural** provider-tolerance behavior on structured output |
| `autonomous_lifecycle.py:138` | `state.failure_kind` read | vocabulary reuse |
| `autonomous_development_stage.py` (97, 293, 339) | fresh-session convention; `verification_invalid` kind | vocabulary reuse |
| `verification.py:1197-1279` | local `failure_kind` for external verification commands (`permission_denied/timeout/process_error/invalid_json/unknown`) — same field name, different producer (follow-up plan N6) | **false positive** (name collision) |
| `verification_environment_capabilities.py` | probes Linux namespace sandbox/browser availability; no Claude semantics despite name proximity to `EnvironmentCapabilitySnapshot` | **false positive** |
| `autonomous_stage_outcome.py`, `task_graph.py` | no Claude markers | neutral |

## 4. Architectural coupling register (target owner, phase, risk, protecting tests)

| # | Coupling | Current semantics | Target owner | Phase | Compat risk | Protecting tests |
|---|---|---|---|---|---|---|
| C1 | CLI flag assembly + process launch (`ClaudeRunner.run`) | builds `claude -p ...` argv, stdin transport, per-OS process group | `ClaudeBackend` | A2 | low (mechanical move) | `test_claude_resume.py`, `test_claude_large_prompt_stdin.py`, `test_claude_permissions.py`, `fake_claude_helpers.py` |
| C2 | `ClaudeRunResult` + `FailureKind` taxonomy (incl. ModelArts codes) | 17-value normalized kind; ModelArts 81019/81021/81022/81023/81101 → kind + raw code in `raw_response` | neutral `harness_backend` types; mapping in `ClaudeBackend` | A1 (types) / A2 (mapping) | medium — vocabulary is load-bearing for recovery/retry | `test_failure_classification.py`, `test_claude_result.py`, `test_transient_api_retry.py` |
| C3 | stream-json consumption + incremental events | NDJSON parse, result capture, SIGTERM drain, event dispatch to callback | `ClaudeBackend` emits normalized incremental events | A2 | high — kill decisions depend on event timeliness | `test_claude_process_monitor.py`, `test_claude_process_callback.py`, `test_claude_timeout.py`, `test_claude_usage.py` |
| C4 | progress/liveness event taxonomy (`progress_monitor`) | Claude `system` subtypes + Anthropic SSE classified into actor/phase model; timeouts → kill reasons | neutral event normalization at Backend boundary; policy stays in runtime | A1 (event types) / A2 (adapter) | high — misclassification changes timeouts | `test_claude_process_monitor.py`, `test_idle_timeout_session_recovery.py` |
| C5 | context usage extraction (`context_guard.extract_context_usage`) | Anthropic usage keys from `assistant.message.usage`/`message_start` | `ClaudeBackend` normalized usage events | A2 | medium | `test_context_guard.py`, `test_context_guard_cli.py` |
| C6 | session identity & `--resume` chain | `claude_session_id` persisted (v1+v2), `session_generation` rotation policy, retry re-chains resume id, timeout reuse rule | opaque `HarnessSessionRef` interpreted by `ClaudeBackend` | A2/A3 | high — legacy archives | `test_claude_resume.py`, `test_autonomous.py`, `test_task_resume.py`, `test_autonomous_stage_cli.py` |
| C7 | effort vocabulary (`effort.py`) | Claude-only `--effort` levels, persisted in state | capability-declared provider option | A1/A2 | low | `test_effort.py`, `test_claude_effort.py` |
| C8 | structured-output contract (`--json-schema`, `structured_output`, `"null"` sentinel, inner retry terminal reason) | provider feature relied on by finalizer/execution/diagnoser schemas | `BackendCapabilities.structured_output` + adapter | A2 | high — protocol correctness | finalizer/result/proposal tests, `test_autonomous_stage_cli.py` |
| C9 | transient retry policy (`transient_api_retry`) | kind-driven, permanent-marker downgrade, 5/15/45 s | neutral policy over normalized `BackendFailure` | A1/A2 | medium | `test_transient_api_retry.py`, `test_budgeted_claude_runner.py` |
| C10 | budget/usage accounting typed on `ClaudeRunResult` | `BudgetTracker.record(ClaudeRunResult)` | neutral per-attempt `Usage` type, recorded exactly once per attempt by the Controller-side invoker — no retries hidden in the backend (ADR-0001 §2.7) | A1 (type) + A2 (invoker) | low | `test_budgeted_claude_runner.py` |
| C11 | per-call artifacts (`run_logger`) | JSON + `.events.ndjson` per call, prompt hash, metadata | adapter-owned **per-attempt** artifact handle; logged single-attempt provider execution may remain inside the Claude adapter (ADR-0001 §2.7) | A2 | low | `test_logged_claude_runner.py` |
| C12 | environment capability probe (`claude mcp list`, `mcp__*` rules) | pre-invocation probe, snapshot rotation, prompt injection | `ClaudeBackend` capability probe (declared, not required) | A2 | medium — behavior differs per backend | `test_autonomous_environment_capabilities.py`, `test_autonomous_capability_cli.py`, `test_autonomous_stage_execution_capabilities.py` |
| C13 | persisted state fields (§3.3) | v2 frozen shape carries Claude-named fields | keep names as legacy compatibility; new `backend_id`/opaque ref/contract version added alongside | A3 | high — 56 files/~1,150 access sites; v2 frozen-shape tests | `test_checkpoint_serialization.py`, `test_failure_classification.py:251,547-548`, `test_autonomous_stage_cli.py` (schema pins), `test_progress_state_recovery.py` |
| C14 | legacy pipeline runner typing (`task_runtime`, `execution.py`, `recovery.py`, `review.py`, `planning.py`, `repository_inspection.py`) | `TaskRuntimeContext.runner: BudgetedClaudeRunner`, dict-state session fields | same port via the Controller-side invoker around `HarnessBackend` (ADR-0001 §2.7; budget checks + retry loop are invoker-owned, not backend-owned) | A2 | medium | `test_task_launcher.py`, `test_task_retry_launcher.py`, `test_recovery.py`, `test_task_resume.py` |
| C15 | cancellation/process lifecycle | monitor callback returns kill reason; SIGTERM→SIGKILL group kill; SIGTERM-drain preserves final result | invocation-scoped `cancel(invocation_id)` + adapter kill semantics; drain preserved | A1/A2 | medium — evidence loss on kill | `test_claude_timeout.py`, `test_claude_process_error.py`, `test_idle_timeout_session_recovery.py` |
| C16 | CLI flags/help naming (`--claude-executable` etc.) | user-facing provider naming | retained-compatibility decision (flag stays; may gain `--backend` later) | retained | none (naming only) | `test_autonomous_stage_cli.py` |
| C17 | verification command `failure_kind` (`verification.py`) | orchestrator-local vocabulary, not provider | retained-compatibility decision (no migration; documented name collision) | retained | none | `test_recovery_policy.py`, follow-up plan N6 |

## 5. Roadmap assumptions checked against code

`docs/architecture/harness-neutral-task-pack-roadmap.md` claims vs. inspected reality:

1. **Async protocol shape (§5.2).** The roadmap sketch declares `async def start/execute/resume/cancel`. The entire runtime is synchronous, thread-based (`subprocess.Popen`, monitor threads, `queue.Queue`), and threaded through LangGraph handlers and CLI argparse. **Correction:** v0 must be a synchronous port; an async rewrite is out of scope and would be a flag-day rewrite the plan forbids. Deferred alternative recorded in ADR-0001. The sketch is now marked **superseded in place** in the roadmap (§5.2), and ADR-0001 replaces the four-operation shape with a single synchronous `invoke` (fresh or continuing a prior ref) plus invocation-scoped `cancel(invocation_id)`.
2. **"core 不解析 Claude 专属 event" (§5.2 rules).** Two Controller-side policy modules (`progress_monitor.py`, `context_guard.py`) currently parse Claude/Anthropic event shapes to drive timeouts and context kills. The boundary cannot be outcome-only. **Resolution:** ADR-0001 freezes a minimal normalized incremental-event set (usage snapshot, model activity, tool phase, api retry) emitted by the Backend; extraction moves to the adapter in A2, policy stays in core.
3. **Thin ClaudeBackend (§5.3, §11 estimates).** Coupling is not confined to one call site but spread over the invocation chain (prompt composition with capability injection, session attribution by `call_kind`, fresh-session finalizer/audit conventions, retry resume re-chaining). The 2–4 day "thin adapter" estimate holds only for C1–C3; C6/C12/C14 make A2 the largest stage. Recorded in the A1–A4 plan.
4. **Session opacity (§5.2/§5.4).** Session identity today is not a bare string: `session_generation` rotation policy, `interrupted_resume_attempted_stage` one-shot reuse, per-`call_kind` attribution fields, and retry-time resume re-chaining all key off it. The ADR keeps `HarnessSessionRef` purely opaque (backend_id + opaque id) and moves attribution onto the invocation request's `call_kind` — the caller's role travels with the request, not with session identity.
5. **New-state fields (§5.4).** The v2 on-disk schema was frozen 2026-08-25 *without* `backend_id`/`opaque_session_ref`/`backend_contract_version`. Adding them is an additive A3 change that must keep v1 archives readable and v2 frozen-shape tests green; the ADR sets the fail-closed version rule.
6. **Provider layering.** ModelArts (Huawei MaaS) error codes arrive *inside Claude CLI error text*; there is exactly one provider process boundary. `ClaudeBackend` therefore owns a two-level normalization (CLI terminal reason → provider error code) recorded in the ADR; raw text remains diagnostic provenance.
7. **A0 status row (§10).** The roadmap's "A0 execution brief prepared，未实施" is superseded by this delivery (status/link update only; historical rows untouched).

## 6. Tests and fixtures touching provider semantics

91 test files match the provider-name pattern (1,345 occurrences). Central ones:
`fake_claude_helpers.py` + `conftest.py` (fake `claude` CLI scripts driving the real
runner), `test_claude_resume.py`, `test_claude_result.py`,
`test_failure_classification.py` (incl. fixtures like
`tests/fixtures/run2_api_error_too_many_requests_with_permission_denials.json`),
`test_transient_api_retry.py`, `test_effort.py`, `test_claude_effort.py`,
`test_budgeted_claude_runner.py`, `test_logged_claude_runner.py`,
`test_claude_process_monitor.py`, `test_claude_process_callback.py`,
`test_claude_process_error.py`, `test_claude_timeout.py`, `test_claude_usage.py`,
`test_claude_large_prompt_stdin.py`, `test_claude_permissions.py`,
`test_context_guard.py`, `test_context_guard_cli.py`,
`test_autonomous_environment_capabilities.py`, `test_autonomous_capability_cli.py`,
`test_autonomous_invocation.py`, `test_autonomous_invocation_provenance.py`,
`test_autonomous.py`, `test_autonomous_stage_cli.py`, `test_task_resume.py`,
`test_task_launcher.py`, `test_idle_timeout_session_recovery.py`, `test_recovery.py`.
These are compatibility assets, not couplings to remove; A4's shared contract tests
reuse the fake-script harness.

## 7. Completeness appendix (reproducible)

Commands run at HEAD `b64cf3a` from the repository root:

```bash
grep -rilE 'claude|anthropic|modelarts' --include='*.py' src | wc -l   # 42
grep -rilE 'claude|anthropic|modelarts' --include='*.py' tests | wc -l # 91
grep -rioE 'claude|anthropic|modelarts' --include='*.py' src | wc -l  # 458
grep -rioE 'claude|anthropic|modelarts' --include='*.py' tests | wc -l # 1345
grep -rioE 'modelarts' --include='*.py' src tests | wc -l              # 16
grep -rciE 'modelarts\.[0-9]+' --include='*.py' src | grep -v ':0'
# -> src/long_agent_orchestrator/claude_runner.py:6   (only site of code matching)
```

Of the 42 matched production modules: 24 contain architectural coupling (C1–C15
register), 5 are vocabulary/name reuse only (`checkpoint.py`,
`autonomous_lifecycle.py`, `autonomous_development_stage.py`,
`autonomous_plan_runtime.py` kinds, `timeouts.py`), 2 are name-collision false
positives (`verification.py`, `verification_environment_capabilities.py`), and the
remainder are prose-only/help text (§3.5–3.6). Every matched file was inspected and
classified; no production file with Claude/Anthropic/ModelArts semantics was left
unclassified. This inventory makes no implementation claim: no Backend port,
adapter, or ScriptedBackend exists at this revision.
