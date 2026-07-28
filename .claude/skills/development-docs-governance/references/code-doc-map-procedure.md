# Code–Doc Map Procedure

Build a bidirectional map: which code changes require which doc updates,
and which docs depend on which code.

## Steps

1. **Scan source code** for public surfaces:
   - CLI commands and subcommands (argparse, click, typer, etc.)
   - Public classes and functions (non-underscore, non-internal)
   - Configuration schemas (Pydantic models, dataclasses, YAML/JSON schema, env vars)
   - Directory structure (src layout, package names)
   - Entry points (pyproject.toml `scripts`, `console_scripts`)
   - API endpoints (if applicable)

2. **For each public surface, record:**
   - Code location (file:line)
   - Surface type (cli | class | function | config | directory | entrypoint | api)
   - Current signature or shape (read from actual code, not guessed)
   - Which documents reference it (search doc files for the name/path)
   - Which documents *should* reference it but don't

3. **Build the reverse index:** for each document, list which code surfaces
   it references.

## Rules

- **Never guess implementation from file names.** Always `Read` the file.
- If a code artifact cannot be confirmed, mark it `unknown`.
- If a doc references something that doesn't exist in code, flag as broken reference.
