/goal Correct the reviewed Stage A1 implementation and design using the approved attempt-level invoke decision. Do not implement A2. Completion requires an internally consistent contract, focused and full gates passing, and exact final evidence.

Read AGENTS.md, ADR-0001, the A1-A4 plan, coupling inventory C6/C10/C11/C14/C15, and current A1 changes. Do not launch subagents or repeat broad research.

Approved architecture:
1. One HarnessBackend.invoke is exactly one real provider/API attempt. A logical Controller call has a stable invocation_id; each retry reuses it and increments attempt_ordinal from 1. ExecutionOutcome.usage and ArtifactRef describe only that attempt.
2. Controller owns budget checks, retry policy/scheduling, aggregation, and replay deduplication. ClaudeBackend must not hide retries inside invoke. Amend ADR and plan: A2 adapts/refactors BudgetedClaudeRunner into a neutral Controller-side invoker around HarnessBackend; transient_api_retry stays core. Logged provider execution may remain inside the Claude adapter. A3 replay identity is invocation_id plus attempt_ordinal, not turn ordinal.
3. A budget refusal before launch performs no Backend invoke and produces no Usage. Every returned Usage is recorded once; duplicate delivery of the same invocation_id and attempt_ordinal is ignored.

Correct A1 types without active-path wiring:
- Add attempt_ordinal to InvocationRequest, at least 1.
- Add process_monitor_interval_seconds, default 1.0 and positive, preserving watchdog timing.
- Replace the closed three-value CallKind Literal with an extensible, non-empty Controller-owned string role. Tests accept autonomous roles and legacy roles such as plan_task and review_step. Backend does not interpret it.
- Add neutral artifact/log context on InvocationRequest sufficient for task_id, operation name replacing node_name, and metadata.
- Add explicit tool_controls capability. Non-empty allowed_tools or any non-None available_tools require it. permission_mode and safe_mode retain separate checks.
- BackendCapabilities declares supported provider-option names. Undeclared option names fail pre-invocation; effort additionally requires value membership in effort_levels.
- Preserve immutable per-attempt Usage, singular InvocationOutcome, invocation-scoped cancel, environment_probe as the sole optional observation, and FailureKind identity.
- Validate nonblank invocation_id, prompt and call_kind; positive max_turns, optional timeout, and monitor interval.

Update only ADR-0001, the A1-A4 plan, coupling inventory ownership statements, and append one correction row to architecture_followup_plan.md. Do not rewrite the archived roadmap unless a directly contradictory normative sentence needs minimal correction. Keep A1 planned until Codex acceptance.

Update tests/test_harness_backend_types.py to pin corrected shapes and fail-closed cases. The only active production edit remains the mechanical FailureKind relocation in claude_runner.py. No adapter, registry, state/schema, CLI, consumer migration, completion claim, or commit.

Run tests/test_harness_backend_types.py and tests/test_failure_classification.py first. Then run uv run pytest -q, uv run ruff check ., uv run mypy src, and git diff --check. Resolve all failures in scope. Final output must list changed files and gate outputs, state the attempt-level ownership rule, and confirm no A2 work or commits.
