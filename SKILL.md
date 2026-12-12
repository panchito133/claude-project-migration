---
name: project-migration
description: Package a project (code, git history, SQLite data, Claude memory notes) into a verified zip and install it on another PC, merging with whatever already exists there instead of overwriting. Use when the user says "migrate the project", "package the project", "install this migration package", "work on two PCs", "move this project to another machine", "migrar el proyecto", "llevarme el proyecto a otro PC", "empaqueta el proyecto", or hands you a *-migration-*.zip (or an older *-migracion-*.zip).
license: MIT
metadata:
  author: panchorus
  version: "1.0"
---

# project-migration

Tool (Python, standard library only; it also ships inside every zip as `migrate.py`):

```
python "{{SKILL_DIR}}/scripts/migrate.py" pack    "<project>" [--out DIR] [--memory-cwd "<path>"] [--apply]
python "{{SKILL_DIR}}/scripts/migrate.py" install "<package.zip>" --dest "<path>" [--memory-cwd "<path>"] [--apply] [--install-deps] [--run-verify]
```

**Without `--apply` it only simulates.** Always: 1) simulate, 2) show the user the plan, 3) ask for their OK, 4) `--apply`.

## Pack (source PC)

1. Simulate: `pack "<project>"`. Review with the user: excluded files, memory notes included,
   warnings (running processes, uncommitted git changes).
2. If processes are running (servers, loops, `auto`), ask the user to stop them; `--apply` refuses to run while
   they exist. Warn the user **not to run them on two PCs at once** (per-account/IP limits, databases that diverge).
3. Memory: the path depends on **where Claude Code is opened from**. If the user opens Claude in the parent
   folder (e.g. `C:\Projects`) and not in the project, use `--memory-cwd "<parent>"`. That memory may contain
   notes from other projects: show the user the list first.
4. `--apply` creates `<project>-migration-<date>.zip`: code + `.git` + SQLite databases (consistent copy using the
   backup API) + memory + `manifest.json` (hashes, rows per table) + `README-MIGRATION.md` + this script.
   It verifies the zip's integrity at the end.
5. Never included: cookie and session files, `.env*`, keys and certificates, logs, SQLite `-wal`/`-shm` files,
   `__pycache__`, `node_modules`, venv and old backups such as `*.bak` or `data.backup-2026.db` (the 2 most recent
   are kept). Source code is never excluded for its name (`session_manager.py` is packed).

## Install (destination PC)

The installer reads the zip through `manifest.json`, so packages made by older versions (`*-migracion-*.zip`,
`README-MIGRACION.md`) install the same way.

1. Simulate: `install package.zip --dest "<path>"`. It says whether the destination is new or existing and what it would do.
2. **Existing destination = merge, never replace**:
   - git: tag `pre-migration-<date>` (to roll back), fetches the package history and merges; on conflict it
     aborts without touching anything. Requires a destination with no uncommitted changes.
   - differing files: saved under `_migration/<date>/`; nothing is overwritten.
   - SQLite databases: if one already exists, the package's copy is saved as `*.migrated.db` and rows per table
     are compared. Decide with the user which one is better; do not compare hashes (SQLite rebuilds indexes on open).
   - Claude memory: copies what is missing, anything different goes to `*.migrated.md`, `MEMORY.md` only gets
     lines appended. **Never overwrite Claude memory notes.**
3. It stops at the first error. It does not install dependencies unless `--install-deps` is given; otherwise it only lists them.
4. At the end it verifies: files present (and identical on a fresh install), rows per table equal to the
   manifest. The package's `verify` command (`.migrate.json`) is shown in the plan and runs ONLY with
   `--run-verify`: show it to the user and add the flag only if they recognise it. Exit code 2 = problems found.

## Optional project config: `.migrate.json`

```json
{"exclude": ["*.tmp"], "keep_backups": 2, "verify": "python app.py doctor",
 "warn_processes": ["app.py"], "tools": ["ffmpeg", "yt-dlp"]}
```

## Afterwards

Tell the user: open Claude Code in the same folder (memory is computed from the path), say "continue with the
pending items", and do not keep working on the old PC at the same time without packing again.
