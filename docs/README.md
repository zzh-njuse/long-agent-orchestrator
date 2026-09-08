# Documentation map

Updated 2026-09-08 before Task Pack design work.

## Current contracts

- [Project README](../README.md): CLI and capability status.
- [Agent protocol](agent/PROTOCOL.md): PLAN, execution and verification.
- [Lifecycle](autonomous-lifecycle.md): continuation and recovery boundaries.
- [Human authority](human-autonomy-boundary.md): approval and verification.
- [Audit runtime](task-audit-runtime-foundation.md): persisted audit contracts.
- [Repair loop](audit-repair-loop.md): repair and re-audit authority.

Current features include planning-only bootstrap, blocking initial PLAN approval,
a reviewed unified Development turn fuse, and bounded structural stage splitting.
Controlled execution maps repository-path arguments to `/workspace`, preserves
executable paths and requested-argv provenance, and recognizes npm lifecycle
commands after directory options when binding dependencies.

## Design and historical records

[Backend A1–A4](tasks/harness_backend_a1_a4_implementation_plan.md) are implemented
with recorded validation. Claude is the only real backend; ScriptedBackend is
offline. [Task Pack](architecture/harness-neutral-task-pack-roadmap.md) remains
future work, with interface sketches rather than a frozen implementation brief.
Historical architecture and task briefs retain decisions and acceptance evidence;
their dated status statements do not override the current contracts above.
