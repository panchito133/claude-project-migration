# claude-project-migration

[Español](README.es.md)

A skill for Claude Code (and Kiro) that moves a project to another PC **without overwriting anything there**.
It packs code, git history, SQLite databases and Claude's memory notes into one verified zip, and installs
it on the other machine by merging with whatever already exists.

Python 3.10+, standard library only. No dependencies.

## What it does

**Pack (source PC)** creates `<project>-migration-<date>.zip` with:
- the code and the `.git` history,
- SQLite databases (a consistent copy made with SQLite's backup API),
- Claude Code's memory notes for the project,
- `manifest.json` (file hashes, rows per table), a `README-MIGRATION.md` and a copy of the script itself.

It never includes cookies, sessions, `.env`, keys, logs, `__pycache__`, `node_modules`, virtual environments
or old backups (only the 2 newest are kept). It refuses to pack while the project's processes are running.

**Install (destination PC)** never replaces. If the destination already exists, it merges:
- **git:** creates a `pre-migration-<date>` tag to go back to, brings in the package history and merges; on
  conflict it aborts without touching anything.
- **different files:** go to `_migration/<date>/`; nothing is overwritten.
- **SQLite:** an existing database stays; the package's copy is saved as `*.migrated.db` and rows per table
  are compared, so you decide which one is more complete.
- **Claude memory:** copies what is missing, differing notes go to `*.migrated.md`; `MEMORY.md` only gains lines.

It stops at the first error and installs no dependencies unless you pass `--install-deps`. The package's own
check command (`verify` below) is shown in the plan and only runs with `--run-verify`, so a zip from someone
else cannot run anything on your PC.

Everything **simulates by default**; nothing is written until you add `--apply`.

## Install the skill

Copy this folder to `~/.claude/skills/project-migration` (Claude Code) or `<project>/.kiro/skills/project-migration`
(Kiro), then open a new chat and say *"package this project to move it to another PC"*.

## Use it without the skill

```
python scripts/migrate.py pack    "<project>" [--out DIR] [--memory-cwd "<path>"] [--apply]
python scripts/migrate.py install "<package.zip>" --dest "<path>" [--memory-cwd "<path>"] [--apply] [--install-deps] [--run-verify]
```

Run each without `--apply` first to see the plan.

Claude Code computes the memory folder from the path where it is opened. If you open Claude in a parent folder
and not in the project, pass `--memory-cwd "<parent>"`; that memory may hold notes from other projects, so review
the list before packing.

Optional `.migrate.json` in the project:

```json
{"exclude": ["*.tmp"], "keep_backups": 2, "verify": "python app.py doctor",
 "warn_processes": ["app.py"], "tools": ["ffmpeg", "yt-dlp"]}
```

## After moving

Open Claude Code in the same folder (memory is looked up by path), and do not keep working on the old PC without
packing again. Do not run the same long-running jobs on both PCs at once (account/IP limits, diverging databases).

## Related

[KCC: Kiro Claude Compatibility](https://github.com/panchito133/kiro-claude-compatibility) makes Kiro work like Claude Code and
migrates a Claude Code project to Kiro on the same PC. This repository is the other direction of travel: the same
Claude setup on a different PC.

## Tests

`python -m unittest discover -s tests` runs end-to-end tests (pack, install, merge, never overwriting) in temporary
folders with a fake HOME. They take about 30 seconds.

## Support

If this saved you time and you want to say thanks, you can subscribe to my YouTube channel: [Panchorus](https://www.youtube.com/@Panchorus). Entirely optional.

## License

[MIT](LICENSE)
