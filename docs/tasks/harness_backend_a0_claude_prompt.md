# Claude execution prompt — Harness Backend A0

Work directly in the current repository. Do **not** invoke this repository's
`long-agent`, autonomous runtime, or any self-orchestration command.

## Scope

Execute only Track A0: repository inspection and architecture documentation. Do not
implement Backend source code, change tests, or begin Task Pack work.

Read these files completely before editing:

1. `AGENTS.md`
2. `docs/tasks/harness_backend_a0_requirements.md`
3. `docs/architecture/harness-neutral-task-pack-roadmap.md`
4. `docs/tasks/recovery_architecture_master_implementation.md`
5. `docs/tasks/architecture_followup_plan.md`
6. `docs/architecture/claude-native-harness-refactor-plan.md`

The authoritative acceptance criteria are the four HBA0 Requirements in
`docs/tasks/harness_backend_a0_requirements.md`. Satisfy all of them.

## Required deliverables

Create:

- `docs/architecture/harness-backend-coupling-inventory.md`
- `docs/architecture/ADR-0001-harness-backend-boundary.md`
- `docs/tasks/harness_backend_a1_a4_implementation_plan.md`

Then update only the appropriate current-status/link locations in:

- `docs/architecture/harness-neutral-task-pack-roadmap.md`
- `docs/tasks/architecture_followup_plan.md`

## Working rules

- Inspect every production file containing real Claude, Anthropic, or ModelArts
  semantics. Classify false positives, compatibility names, tests, and prose
  separately from architectural dependencies.
- Prefer the built-in Read, Glob, and Grep tools. Do not spend turns enumerating
  entire directories or dumping large files when targeted inspection is sufficient.
- Write the three deliverables incrementally. Do not postpone all file creation until
  the end of the session.
- Do not use TaskCreate or TaskUpdate as a substitute for repository deliverables.
- Do not modify anything under `src/`, `tests/`, `README.md`, `PROTOCOL.md`,
  `pyproject.toml`, or `.agent/`.
- Do not create `docs/agent/PLAN.json`, `TASK.md`, `HANDOFF.md`, `DECISIONS.md`, or
  `STAGE_RESULT.json`.
- Preserve existing frozen Controller, verification, recovery, and human-authority
  decisions. If the archived roadmap conflicts with code evidence, record and resolve
  the conflict in the ADR.
- Do not claim that Backend decoupling, Task Pack SDK, or cross-Harness compatibility
  is implemented.

## Verification before returning

Run:

```bash
git diff --check
git status --short
git diff --stat
```

Also verify mechanically that:

- all three required deliverables exist and are non-empty;
- all repository paths and symbols cited in the inventory exist;
- the final diff contains no changes outside the five permitted documentation files;
- the documents contain no unresolved `TODO`, `TBD`, or “inspect later” placeholders.

Return a concise summary containing:

1. the three deliverables;
2. the most important ADR decisions;
3. any roadmap assumptions corrected by code evidence;
4. verification results;
5. the exact list of changed files.
