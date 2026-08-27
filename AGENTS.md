# Repository Agent Instructions

These instructions apply to the whole repository.

## Canonical future-design archive

The long-term design for removing the hard Claude dependency and evolving toward a
Harness-neutral Task Pack system is archived at:

`docs/architecture/harness-neutral-task-pack-roadmap.md`

It covers the Backend port, Claude adapter, ScriptedBackend, Task Pack SDK,
Conformance & Fault Lab, reference packs, a second real Harness, and the status
language used in interviews or project descriptions.

The roadmap is a design archive, not an implementation claim. Preserve the explicit
distinction between `implemented`, `validated`, `designed`, and `planned`.

## Required command environment

This repository lives in the Ubuntu 22.04 WSL filesystem at:

`/home/agent/projects/long-agent-orchestrator`

The Codex default Windows/PowerShell command launcher is unreliable for this
workspace. It can fail before the requested command starts with:

`helper_unknown_error: setup refresh had errors`

The built-in patch helper may fail similarly when it tries to write the repository
through the UNC path `\\wsl.localhost\Ubuntu-22.04\...`.

For repository inspection, tests, and normal commands, invoke WSL explicitly:

```powershell
C:\Windows\System32\wsl.exe -d Ubuntu-22.04 -- bash -lc \
  "cd /home/agent/projects/long-agent-orchestrator && <command>"
```

Operational rules:

- Prefer the WSL-native path and Linux toolchain for every repository command.
- Run Python project commands inside WSL, for example `uv run pytest -q`,
  `uv run ruff check .`, and `uv run mypy src`.
- Treat `setup refresh had errors` as a Windows launcher/mount-helper failure, not as
  evidence that the repository or WSL environment is broken.
- A garbled localhost/WSL warning may appear before command output; if the command
  exits successfully, the warning is non-blocking.
- If the patch helper cannot write the UNC workspace, author the change as a patch in
  an available writable Windows staging path, validate it with `git apply --check`
  inside WSL, and apply it there. Do not replace patch-based editing with ad-hoc file
  rewriting.

## No self-orchestration

Do not use this repository's own `long-agent autonomous-start`,
`autonomous-resume`, `autonomous-intervene`, or related autonomous runtime to
modify this repository itself. The orchestrator under development must not use its
target repository as itself during implementation work.

For roadmap implementation phases:

- First inspect the repository and prepare a bounded implementation brief, prompt,
  acceptance criteria, and verification commands.
- Then either invoke the external Claude Code CLI directly with `claude -p` when the
  user explicitly asks Codex to execute it, or give the exact command to the user.
- By default, let the user run Claude and report the result for review.
- Do not start autonomous monitoring, polling, or background supervision unless the user explicitly requests it.
- Do not add `--max-budget-usd`, turn limits, artificial timeouts, or similar
  execution caps to Claude commands unless the user explicitly asks for that exact
  limit.
