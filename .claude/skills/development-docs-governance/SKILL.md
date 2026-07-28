---
name: development-docs-governance
description: >
  Documentation governance for development projects. Called explicitly by the
  orchestrator with a mode (impact | audit | release_gate). Not auto-triggered.
---

# Development Docs Governance

Keep technical documentation honest, complete, and synchronized with the
codebase. Produce actionable JSON — not prose reports.

## Modes

| Mode | Purpose | Scope |
|------|---------|-------|
| `impact` | **Default.** Check only docs affected by the current code change. | Diff-referenced docs only. |
| `audit` | Full documentation inventory and validation. | All docs in repo. |
| `release_gate` | Verify release-required docs exist and are current. | README, API, CLI, config, migration, deploy. |

The caller must pass `mode` in the evidence bundle. If omitted, default to
`impact`.

## Input (Evidence Bundle)

| Field | Required | Description |
|-------|----------|-------------|
| `mode` | no | `impact` (default) \| `audit` \| `release_gate` |
| `changed_files` | yes (impact) | Files changed in this step/PR |
| `changed_public_surfaces` | no | CLI, API, config, directory changes |
| `doc_paths` | no | Known doc locations (if not provided, scan repo) |
| `code_paths` | no | Source code roots (if not provided, infer) |
| `link_validator` | no | Name of a web-fetch tool the caller provides for URL checks |

If required fields for the chosen mode are missing, return with
`missing_evidence` populated and `status: incomplete`.

## Review Mode vs. Update Mode

- **Review mode** (default): identify problems, produce `documentation_debt`.
  Does not modify any files.
- **Update mode**: caller explicitly requests doc modifications. Skill may
  suggest edits but does not write files directly.

The caller sets `update_mode: true` if edits are desired.

## Processing

### impact Mode

1. From `changed_files`, determine which code surfaces changed.
2. Look up which docs reference those surfaces (see references/ for
   code–doc mapping procedure).
3. For each affected doc, validate references against current code.
4. Group results by topic (see references/grouping-strategy.md).
5. Output compact JSON with only affected docs.

### audit Mode

1. Run full inventory (see references/inventory-procedure.md).
2. Build code–doc map (see references/code-doc-map-procedure.md).
3. Validate all references. Group by topic, code reference, and authority
   source — **never compare all doc pairs**.
4. Detect gaps: public surfaces without docs, missing ADRs, missing migration
   guides.
5. Run reader-test questions (see references/reader-test-procedure.md).
6. Output full JSON report.

### release_gate Mode

1. Check existence and currency of release-required docs:
   - README (project overview, quickstart)
   - API docs (public interface reference)
   - CLI docs (commands, flags, examples)
   - Config docs (all keys documented)
   - Migration guide (breaking changes)
   - Deployment docs (install, configure, run)
2. For each: present / absent / stale.
3. All release-required docs must be `current`. Any `stale` or `absent`
   is a gate failure.

## Grouping Strategy

Do **not** compare all document pairs. Instead:

1. Group docs by **topic** (e.g., "CLI", "config", "API", "deploy").
2. Within each topic, group by **code reference** (which module/class they
   describe).
3. Within each code-reference group, identify the **authoritative source**
   and mark others as derived.
4. Compare only within a group — never across unrelated topics.

See `references/grouping-strategy.md` for details.

## Link Validation

- Use the web-fetch tool named in `link_validator` (provided by caller).
- Do **not** hardcode `WebFetch` or any specific tool name.
- Do **not** rely solely on HTTP HEAD — a 200 HEAD with empty/garbage body
  is not a valid link. Prefer GET and check that content is non-empty.
- If no `link_validator` is provided, mark all URL checks as `unknown`.

## Output

Return strict JSON. Schema varies by mode.

### impact / release_gate (compact)

```json
{
  "mode": "impact | release_gate",
  "status": "pass | fail | incomplete",
  "summary": "1-2 sentence result",
  "affected_docs": [
    {
      "path": "...",
      "status": "current | stale | missing_reference | broken_link",
      "issues": [
        {"claim": "...", "artifact": "...", "result": "fail|unknown", "detail": "..."}
      ],
      "label": "fact|inference|unknown"
    }
  ],
  "documentation_debt": [
    {
      "doc_path": "...",
      "topic": "...",
      "issue": "...",
      "severity": "blocking | milestone | low",
      "label": "fact|inference"
    }
  ],
  "gate_result": {
    "ready_for_release": true,
    "blocking_debt_count": 0,
    "milestone_debt_count": 0,
    "low_debt_count": 0
  },
  "missing_evidence": [
    {"field": "...", "why_needed": "..."}
  ]
}
```

### audit (full)

All fields from compact output, plus:

```json
{
  "documentation_inventory": [
    {"path": "...", "readers": "...", "authority": "authoritative|derived|orphan|stale", "last_edited": "...", "size_lines": 0, "status": "current|stale|conflict|orphan|empty"}
  ],
  "code_documentation_map": {
    "code_to_docs": [
      {"artifact": "...", "type": "cli|class|function|config|directory|entrypoint|api", "location": "file:line", "docs_to_update": [], "missing_from_docs": []}
    ],
    "docs_to_code": [
      {"doc_path": "...", "referenced_code": [], "broken_references": []}
    ]
  },
  "conflicts": [
    {"doc_a": "...", "doc_b": "...", "topic": "...", "quote_a": "...", "quote_b": "..."}
  ],
  "missing_documents": [
    {"topic": "...", "type": "...", "justification": "..."}
  ],
  "validation_results": [
    {"doc_path": "...", "claim": "...", "artifact": "...", "method": "...", "result": "pass|fail|unknown", "detail": "..."}
  ],
  "reader_test_questions": [
    {"doc_path": "...", "audience": "...", "question": "...", "answerable": true, "gap": "..."}
  ]
}
```

## Debt & Blocking Policy

Documentation debt does **not** unconditionally block every code step.

| Severity | When | Effect |
|----------|------|--------|
| `blocking` | Release-required doc is absent or has broken references | Must be zero before release |
| `milestone` | Milestone-critical doc is stale | Must be zero before milestone sign-off |
| `low` | Minor staleness, cosmetic issues | Tracked but never blocks |

The skill produces `documentation_debt` with severity labels. The orchestrator
decides when to enforce blocking.

## Rules

1. **Read real code.** Never infer from file/directory names. Always `Read`.
2. **Every claim gets a label.** Unverifiable → `unknown`. Never fabricate.
3. **Group, don't pairwise.** Compare docs only within the same topic/code-ref group.
4. **No hardcoded tools.** Use `link_validator` from the evidence bundle.
5. **No HTTP HEAD only.** Validate links with GET + content check.
6. **This skill does not modify orchestrator code.** It produces JSON only.
7. **Compact by default.** Full report only in `audit` mode.
8. **Debt, not blocking.** Produce `documentation_debt`; let the orchestrator enforce.
9. **Missing evidence → incomplete.** Never guess to fill gaps.
