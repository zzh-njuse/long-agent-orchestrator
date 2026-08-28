/goal Complete every checkpoint R0-R6 under the full contract already loaded
from `docs/tasks/recovery_reachability_r0_r6_implementation_plan.md` and leave
the repository clean with all tests, Ruff, mypy and diff checks passing.

Completion requires executable recovery, not labels, route names, advice or
documentation. Every producer of `blocked` or `human_required` must have a
registered disposition: an admissible Controller action changing the root
artifact, explicit external repair, irreversible human choice, or intentionally
terminal state. Status advertises a CLI action only when the same eligibility
validator proves it accepts the state.

Implement canonical-preflight PLAN admission; bounded human-approved repair of
invalid current-stage verification definitions without rerunning Development or
resetting attempts; evidence-based verification recovery-state reconstruction;
PLAN/state reconciliation; recovery of missing/invalid PLAN; blocked graph
diagnosis and cause routing; Requirement authority repair without inferred
truth; provenance-aware overloaded `development_blocked`; and the seven-case
fault lab plus existing-path regressions.

Preserve Requirements, product truth, completed history, attempts, budgets,
usage, replay identity, verification/Audit/human authority and legacy loading.
Models may propose but never mutate Controller authority or select truth.
Operator Intervention remains non-authoritative. Ambiguity fails closed. Do not
duplicate verification policy, weaken tests, fabricate evidence, reset history,
self-orchestrate, use network resources, or touch live R2 state/repository.

Read `AGENTS.md` and all required plan files. Execute checkpoints in order and
make each specified commit after its focused and full gates pass. Fix forward
only; do not amend/reset/rebase. At every checkpoint run focused and affected
architecture tests, then `uv run pytest -q`, `uv run ruff check .`,
`uv run mypy src`, `git diff --check`, and inspect status/diff. Update the
ledger factually.

After R6 repeat the audit and report hashes, exact counts, commands/authority
boundaries, migrations, invariants, remaining external/terminal cases, changed
files by checkpoint, and empty `git status --short`. Do not complete while any
checkpoint, fixture, action, gate, or clean-state requirement is absent.
