/goal Complete every correction in
`docs/tasks/recovery_reachability_post_review_correction.md` against baseline
`b2669c9`, using fix-forward commits only, with all focused and full gates
green and the working tree clean.

Completion requires: status and every command use the same full artifact-aware
eligibility validator, so no advertised executable action can be rejected by
deeper command validation; verification-revision replay cannot treat an
advanced PLAN and cleared HUMAN_REQUIRED state as convergence when bound
verification or PLAN progress is missing; every authoritative PLAN recovery
source passes canonical no-execution verification admission and cannot reset
provable history/attempts; every R2/R3/R4 multi-artifact repair diagnoses all
conflicts and persists deterministic intent before mutation, survives injected
crashes, and converges idempotently; and terminal producer conformance compares
stable per-writer IDs rather than only module names or reason values.

Add negative artifact fixtures, baseline-failing regressions, write-boundary
fault injection, forbidden-command/history-reset PLAN recovery cases, and an
unregistered-writer mutation case. Never return human choice after changing
authority; never skip or duplicate verification, progress, revisions, usage,
attempts, history, or audit. Preserve all existing authority and legacy
contracts, do not weaken tests, do not touch live R2/external state/network, and
do not self-orchestrate.

Include the two authorized correction documents in the first correction commit.
Run focused tests and then full pytest, Ruff, mypy, diff-check from `b2669c9`,
and clean-status validation. Update ledgers factually. Report fix-forward hashes,
exact counts, crash points, shared deep eligibility proof, PLAN admission proof,
producer-ID coverage, remaining intentional external/terminal boundaries, and
empty status. Do not complete while any finding, regression, checkpoint, gate,
or clean-state requirement is absent.
