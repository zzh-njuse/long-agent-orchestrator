/goal Complete every requirement in
`docs/tasks/recovery_reachability_second_post_review_correction.md` from baseline
`d361ee9`, using fix-forward commits only and leaving a clean working tree.

Completion requires four corrections. First, status, CLI, and `recover_plan` use
one request-aware source-admission service: snapshot, immutable revision, and an
optional approved human candidate all pass strict schema/task binding, canonical
no-execution verification preflight, and the applicable history rules. A sole
forbidden snapshot/prior source is never advertised or applied; a valid
`--plan-file ... --approve` request remains reachable when no mechanical source
exists. Second, absent ledger and invalid ledger are distinct: unreadable or
contradictory history fails closed and cannot become empty attempt bounds; rejection
preserves PLAN/state/ledger/audit bytes and all counters. Third, freeze and document
verification command execution as at-least-once: a crash after external execution
but before result persistence may cause one replay, while exactly one durable bound
result becomes authoritative and PLAN progress is applied at most once. Remove all
contradictory exactly-once/no-duplicate provider-execution claims and retain a test
that proves the permitted lost attempt plus durable retry. Fourth, replace direct
mutable-journal overwrites for verification revision, R2, R3, and R4 with the
repository's atomic JSON writer; fault injection before/after replace must leave a
valid old/new phase and replay must converge without duplicate audit, progress,
revision, or durable result application.

Add baseline-failing regressions for forbidden snapshot and prior revision, valid
approved candidate reachability, missing approval/invalid candidate rejection,
corrupt-ledger byte-preserving rejection, at-least-once naming/evidence, and atomic
initial/later journal writes. Do not weaken gates, expand into Task Pack replay
policy, touch live external state/network, self-orchestrate, or rewrite history.
Update the authorized plan/roadmap/follow-up ledgers factually only after code and
tests prove completion. Run the focused command in the brief, then full pytest,
Ruff, mypy, `git diff --check d361ee9..HEAD`, and clean-status validation. Report
