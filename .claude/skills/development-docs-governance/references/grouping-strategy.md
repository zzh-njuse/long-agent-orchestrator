# Grouping Strategy

Avoid O(n²) pairwise document comparison. Instead, group and compare
only within relevant clusters.

## Algorithm

1. **Topic grouping.** Assign each doc to one or more topics:
   - `cli` — command-line interface docs
   - `api` — public API reference
   - `config` — configuration reference
   - `architecture` — design, ADRs, RFCs
   - `deploy` — deployment, operations
   - `migration` — upgrade/migration guides
   - `testing` — test docs
   - `contributing` — contributor guides
   - `general` — README, project overview

2. **Code-reference grouping.** Within each topic, sub-group by the code
   artifact they reference (module path, class name, CLI command name).

3. **Authority identification.** Within each code-reference group:
   - Identify the **authoritative** doc (usually the one closest to the code,
     e.g., inline docstrings or a dedicated reference doc).
   - Mark all others as **derived**.

4. **Compare only within groups.** Check for conflicts and duplication
   only among docs in the same topic + code-reference group. Never compare
   unrelated docs.

## Conflict Detection

Within a group, if two docs describe the same thing differently:
- Record both quotes verbatim.
- Label the conflict as `fact` (if one doc matches code and the other doesn't)
  or `unknown` (if neither can be verified against code).
