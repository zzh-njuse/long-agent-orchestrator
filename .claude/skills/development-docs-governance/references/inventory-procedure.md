# Inventory Procedure

Full documentation inventory for `audit` mode.

## Steps

1. **Find all doc files.** Search for `*.md`, `*.rst`, `*.txt`, `*.adoc`
   outside `.venv`, `node_modules`, `.git`, `__pycache__`. Also check for
   inline docstrings in source files that serve as primary API documentation.

2. **For each document, record:**
   - Path
   - Approximate size (lines)
   - Target readers (developers / operators / API consumers / contributors / all)
   - Last meaningful edit (`git log -1 --format="%ai" <path>`)
   - Whether it is the authoritative source for its topic or a derivative

3. **Classify authority:**
   - **authoritative** — single source of truth for its topic
   - **derived** — generated from or summarizes an authoritative source
   - **orphan** — no clear link to any code or authoritative source
   - **stale** — references code, paths, or behavior that no longer exist

4. **Detect staleness.** For each doc that references code artifacts (module
   names, CLI commands, config keys, file paths, class names, function
   signatures), verify the artifact still exists. Use `grep`, `find`, and
   `Read` — never assume from naming conventions.

5. **Detect gaps.** List topics that have code but no documentation:
   - Public modules without docstrings or README sections
   - CLI subcommands without docs
   - Config keys without reference docs
   - Architecture decisions without ADRs
   - Breaking changes without migration guides
