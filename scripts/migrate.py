#!/usr/bin/env python
"""project-migration: packs and installs a project (code, git, SQLite databases, Claude memory)
so you can work on another PC without losing context. Standard library only.

  python migrate.py pack    <project> [--out DIR] [--memory-cwd PATH] [--apply]
  python migrate.py install <package.zip> --dest PATH [--memory-cwd PATH] [--apply] [--install-deps]

Without --apply it only SIMULATES: nothing is written. Stops at the first error.
Optional configuration in <project>/.migrate.json:
  {"exclude": ["*.tmp"], "keep_backups": 2, "verify": "python app.py doctor",
   "warn_processes": ["app.py"], "tools": ["ffmpeg", "node"]}
"""
import argparse, fnmatch, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, urllib.parse, zipfile
from datetime import datetime
from pathlib import Path

VERSION = 2
EXCL_DIRS = {"__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".idea", ".vscode"}
EXCL_GLOBS = ["*.pyc", "*.log", "*.tmp", ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.pfx", "*.p12",
              "id_rsa*", "id_ed25519*", "cookies*.txt", "cookies*.json", "*.cookies", "*.session", "*.session-journal",
              "secrets.json", "secrets.toml", "secrets.yml", "secrets.yaml", "credentials*.json", "token.json",
              "*-wal", "*-shm", "*-journal"]  # SQLite side files of ANY database name: the snapshot already has their data
DB_GLOBS = ["*.db", "*.sqlite", "*.sqlite3"]
BACKUP_HINT = re.compile(r"(backup|respaldo)", re.I)
BACKUP_TYPES = (".db", ".sqlite", ".sqlite3", ".zip", ".7z", ".tar", ".gz", ".rar")


def is_backup(name):
    """Old copies, judged by the FILE name only: x.bak, data.backup-2026.db, respaldo.zip. Never source code."""
    low = name.lower()
    return low.endswith((".bak", ".old")) or (bool(BACKUP_HINT.search(low)) and low.endswith(BACKUP_TYPES))


def ro_uri(path):
    """Read-only SQLite URI; the path is escaped so '#', '?' or '%' in a folder name are not cut off."""
    return "file:///" + urllib.parse.quote(Path(path).resolve().as_posix().lstrip("/"), safe="/:") + "?mode=ro"


def inside(base, rel):
    """base/rel, refusing anything that would land outside base (zip from elsewhere: '..', absolute, drive)."""
    base = Path(base).resolve()
    t = (base / rel).resolve()
    if base not in t.parents:
        die(f"Dangerous path in the package: {rel}")
    return t


SAFE_NOTE = re.compile(r"^[^/\\:*?\"<>|]+\.md$")
MEM_ROOT = Path.home() / ".claude" / "projects"


class Stop(Exception):
    pass


def die(msg):
    raise Stop(msg)


def slug(path):
    """Claude Code memory folder name for a path (C:\\Projects\\App -> C--Projects-App)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(path).resolve()))


def mem_dir(cwd):
    return MEM_ROOT / slug(cwd) / "memory"


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def git(cwd, *a, check=True):
    r = subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        die(f"git {' '.join(a)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def load_cfg(proj):
    f = Path(proj) / ".migrate.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def running_processes(proj, extra):
    """Processes (best effort, Windows) whose command line mentions the project or words from .migrate.json."""
    if os.name != "nt":
        return []
    keys = [str(Path(proj).resolve()).lower(), *[e.lower() for e in extra]]
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python|node|powershell|pwsh' } | "
          "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=30).stdout
    except Exception:
        return []
    mine = str(os.getpid())
    return [l.strip() for l in out.splitlines()
            if l.strip() and not l.startswith(mine + "\t") and "migrate.py" not in l
            and any(k in l.lower() for k in keys)]


# ---------------------------------------------------------------- pack
def collect(proj, cfg):
    """Returns (included, excluded[(path, reason)], dbs)."""
    proj = Path(proj)
    extra = cfg.get("exclude", [])
    keep = cfg.get("keep_backups", 2)
    inc, exc, dbs, backups = [], [], [], []
    for root, dirs, files in os.walk(proj):
        rel_root = Path(root).relative_to(proj)
        for d in list(dirs):
            if d in EXCL_DIRS:
                exc.append((str(rel_root / d) + "/", "regenerable folder"))
                dirs.remove(d)
        for fn in files:
            p = Path(root) / fn
            rel = p.relative_to(proj)
            if ".git" in rel.parts:
                inc.append(rel)
                continue
            low = fn.lower()
            if any(fnmatch.fnmatch(low, g) for g in EXCL_GLOBS + extra):
                exc.append((str(rel), "secret, log or temp file"))
            elif is_backup(fn):
                backups.append(rel)
            elif any(fnmatch.fnmatch(low, g) for g in DB_GLOBS):
                dbs.append(rel)
            else:
                inc.append(rel)
    backups.sort(key=lambda r: (proj / r).stat().st_mtime, reverse=True)
    inc += backups[:keep]
    exc += [(str(r), f"old backup (the {keep} most recent are kept)") for r in backups[keep:]]
    return inc, exc, dbs


def db_counts(path):
    con = sqlite3.connect(ro_uri(path), uri=True)
    try:
        tabs = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
        out = {}
        for t in tabs:
            try:
                out[t] = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            except sqlite3.DatabaseError:  # virtual tables (FTS) without the module
                out[t] = None
        return out
    finally:
        con.close()


def snapshot_db(src, dst):
    """Consistent copy using the SQLite backup API (works even if the database is in use)."""
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    a = sqlite3.connect(ro_uri(src), uri=True)
    b = sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        b.close(); a.close()


def readme_text(name, man):
    t = [f"# {name}: migration package ({man['created'][:10]})", "",
         "Made with the `project-migration` skill. Install on the new PC:", "",
         "```", "python migrate.py install PACKAGE.zip --dest \"C:\\path\\project\"          # simulate",
         "python migrate.py install PACKAGE.zip --dest \"C:\\path\\project\" --apply  # install", "```", "",
         "## Detected requirements", ""]
    for k, v in man["requirements"].items():
        t.append(f"- {k}: {v}")
    if man["git"]:
        t += ["", f"## Git: branch `{man['git']['branch']}`, last commit `{man['git']['head'][:8]}`"
              + (f", **{man['git']['dirty']} uncommitted files**" if man["git"]["dirty"] else "")]
    if man["databases"]:
        t += ["", "## Databases (rows per table when packed)", ""]
        for d, tabs in man["databases"].items():
            t.append(f"- `{d}`: " + ", ".join(f"{k}={v}" for k, v in tabs.items() if v is not None))
    t += ["", "## Important", "",
          "- Do not run, on two PCs at once, processes with per-account/IP limits or that write to the same database.",
          "- Cookies, sessions, `.env`, logs and `__pycache__` are not included: you must sign in again on the new PC.",
          f"- Claude memory: {len(man['memory'])} notes; they are merged and never overwrite existing ones."]
    return "\n".join(t) + "\n"


def requirements(proj):
    r = {"Python": sys.version.split()[0]}
    p = Path(proj)
    if (p / "requirements.txt").exists():
        r["pip"] = "requirements.txt"
    if (p / "pyproject.toml").exists():
        r["pyproject"] = "pyproject.toml"
    if (p / "package.json").exists():
        r["Node"] = "package.json (npm install)"
    for t in ("git", "ffmpeg", "node") + tuple(load_cfg(proj).get("tools", [])):
        r.setdefault(t, "installed here" if shutil.which(t) else "NOT installed here")
    return r


def cmd_pack(a):
    proj = Path(a.project).resolve()
    if not proj.is_dir():
        die(f"Folder does not exist: {proj}")
    cfg = load_cfg(proj)
    inc, exc, dbs = collect(proj, cfg)
    procs = running_processes(proj, cfg.get("warn_processes", []))
    mcwd = Path(a.memory_cwd).resolve() if a.memory_cwd else proj
    md = mem_dir(mcwd)
    mem_files = sorted(p for p in md.glob("*.md")) if md.is_dir() else []
    isgit = (proj / ".git").exists()
    gi = None
    if isgit:
        gi = {"head": git(proj, "rev-parse", "HEAD"), "branch": git(proj, "rev-parse", "--abbrev-ref", "HEAD"),
              "dirty": len([l for l in git(proj, "status", "--porcelain").splitlines() if l.strip()])}

    size = sum((proj / r).stat().st_size for r in inc) + sum((proj / r).stat().st_size for r in dbs)
    print(f"== Project: {proj}")
    print(f"   Includes {len(inc)} files + {len(dbs)} SQLite database(s) ({human(size)} uncompressed); "
          f"excludes {len(exc)}; Claude memory: {len(mem_files)} notes ({md})")
    if gi and gi["dirty"]:
        print(f"!! Git: {gi['dirty']} uncommitted files. They are copied as they are; commit first if you want a clean history.")
    if isgit:
        tracked = set(git(proj, "ls-files").splitlines())
        leak = [r for r, _ in exc if r.replace("\\", "/") in tracked]
        if leak:
            print(f"!! {len(leak)} excluded file(s) ARE in git (the history carries them anyway): {', '.join(leak[:5])}")
    if not isgit:
        print("!! Not a git repository: it cannot be merged into an existing destination (only missing files are copied).")
    if procs:
        print("!! Running processes that use the project: STOP them before packing (--apply aborts):")
        for p in procs[:8]:
            print("   -", p[:160])
    for r, why in exc[:15]:
        print(f"   excluded: {r}  ({why})")
    if len(exc) > 15:
        print(f"   ... and {len(exc) - 15} more excluded")
    for m in mem_files:
        print(f"   memory: {m.name}")
    if mcwd == proj and md.is_dir() is False:
        print(f"   (no memory in {md}; if you open Claude from the parent folder use --memory-cwd <parent>)")
    if not a.apply:
        print("\nSIMULATION: nothing was written. Repeat with --apply to create the package.")
        return
    if procs:
        die("There are running processes. Stop them and repeat.")

    out = Path(a.out).resolve() if a.out else proj.parent
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    zpath = out / f"{proj.name}-migration-{stamp}.zip"
    if zpath.exists():
        die(f"Already exists: {zpath}")
    man = {"version": VERSION, "created": datetime.now().isoformat(timespec="seconds"), "name": proj.name,
           "source_path": str(proj), "source_slug": slug(proj), "git": gi, "requirements": requirements(proj),
           "files": {}, "databases": {}, "memory": {}, "verify": cfg.get("verify")}
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for r in inc:
            z.write(proj / r, f"project/{r.as_posix()}")
            man["files"][r.as_posix()] = sha(proj / r)
        for r in dbs:
            snap = Path(tmp) / r.name
            snapshot_db(proj / r, snap)
            man["databases"][r.as_posix()] = db_counts(snap)
            z.write(snap, f"project/{r.as_posix()}")
            man["files"][r.as_posix()] = None  # the hash changes on reopen (FTS indexes); compared by tables instead
        for m in mem_files:
            z.write(m, f"memory/{m.name}")
            man["memory"][m.name] = sha(m)
        z.writestr("README-MIGRATION.md", readme_text(proj.name, man))
        z.write(Path(__file__).resolve(), "migrate.py")
        z.writestr("manifest.json", json.dumps(man, indent=1, ensure_ascii=False))
    with zipfile.ZipFile(zpath) as z:
        if z.testzip():
            die("The zip is corrupt")
        n = len(z.namelist())
    print(f"\nOK package: {zpath} ({human(zpath.stat().st_size)}, {n} entries, integrity verified)")
    print("Cookies, sessions, .env and logs are NOT included. Copy it to the other PC and run migrate.py install (it is bundled inside).")


# ---------------------------------------------------------------- install
def safe_extract(z, prefix, dest):
    dest = Path(dest).resolve()
    for n in z.namelist():
        if n.startswith(prefix) and not n.endswith("/"):
            t = (dest / n[len(prefix):]).resolve()
            if dest not in t.parents:
                die(f"Dangerous path in the zip: {n}")
            t.parent.mkdir(parents=True, exist_ok=True)
            with z.open(n) as s, open(t, "wb") as f:
                shutil.copyfileobj(s, f)


def merge_memory(z, man, mdir, apply):
    """Never overwrites: copies what is missing; if different, writes .migrated.md; MEMORY.md only gets lines appended."""
    notes = []
    for name in man["memory"]:
        if not SAFE_NOTE.match(name) or name in (".md", "..md"):
            die(f"Dangerous memory note name in the package: {name!r}")
        src = z.read(f"memory/{name}")
        dst = mdir / name
        if not dst.exists():
            notes.append(("new", name))
            if apply:
                mdir.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src)
        elif name == "MEMORY.md":
            have = dst.read_text(encoding="utf-8", errors="replace")
            new = [l for l in src.decode("utf-8", "replace").splitlines()
                   if l.strip() and l.strip() not in have and l.lstrip().startswith("-")]
            notes.append((f"index: +{len(new)} lines", name))
            if apply and new:
                dst.write_text(have.rstrip("\n") + "\n" + "\n".join(new) + "\n", encoding="utf-8")
        elif dst.read_bytes() == src:
            notes.append(("same", name))
        else:
            notes.append(("DIFFERENT (saved as .migrated.md)", name))
            if apply:
                dst.with_name(dst.stem + ".migrated.md").write_bytes(src)
    return notes


def cmd_install(a):
    zp = Path(a.package).resolve()
    if not zp.is_file():
        die(f"Does not exist: {zp}")
    dest = Path(a.dest).resolve()
    if dest.exists() and not dest.is_dir():
        die(f"--dest is a file, not a folder: {dest}")
    with zipfile.ZipFile(zp) as z:
        if z.testzip():
            die("Corrupt zip")
        man = json.loads(z.read("manifest.json"))
        print(f"== Package: {man['name']} ({man['created']}), source {man['source_path']}")
        print(f"== Destination: {dest}  ->  {'EXISTS: will MERGE' if dest.exists() and any(dest.iterdir()) else 'new'}")
        exists = dest.exists() and any(dest.iterdir())
        missing = [t for t in ("git", "python") + tuple(k for k in man["requirements"] if k in ("ffmpeg", "node"))
                   if not shutil.which(t if t != "python" else "python")]
        if missing:
            print("!! Missing tools on this PC:", ", ".join(missing), "(install them with winget)")
        plan = []
        if not exists:
            plan.append(f"extract {len(man['files']) + len(man['databases'])} files to {dest}")
        else:
            plan += merge_plan(z, man, dest)
        mdir = mem_dir(Path(a.memory_cwd).resolve() if a.memory_cwd else dest)
        mem = merge_memory(z, man, mdir, apply=False)
        print("Plan:")
        for p in plan:
            print("  -", p)
        print(f"  - Claude memory -> {mdir}")
        for st, n in mem:
            print(f"      {n}: {st}")
        if man.get("verify"):
            print(f"  - project check command from the package: {man['verify']!r}")
            print("      " + ("WILL run at the end (--run-verify)" if a.run_verify else
                            "NOT run: read it, and add --run-verify only if you trust it"))
        if not a.apply:
            print("\nSIMULATION: nothing was written. Repeat with --apply to install.")
            return
        print("\n-- Applying (stops at the first error) --")
        if not exists:
            dest.mkdir(parents=True, exist_ok=True)
            safe_extract(z, "project/", dest)
        else:
            apply_merge(z, man, dest)
        merge_memory(z, man, mdir, apply=True)
        deps(dest, a.install_deps)
        return verify(man, dest, fresh=not exists, run_cmd=a.run_verify)


def merge_plan(z, man, dest):
    plan = []
    if man["git"] and (dest / ".git").exists():
        plan.append("git: fetch the package history into a ref and merge (safety tag first; on conflict it aborts and reports)")
    elif man["git"]:
        plan.append("WARNING: the destination is not git but the package is; only missing files are copied")
    new = conflict = 0
    for rel in man["files"]:
        if rel.startswith(".git/"):
            continue
        d = inside(dest, rel)
        if not d.exists():
            new += 1
        elif man["files"][rel] and sha(d) != man["files"][rel]:
            conflict += 1
    plan.append(f"files: {new} new ones are copied; {conflict} different ones are saved in _migration/ (nothing is overwritten)")
    for rel in man["databases"]:
        plan.append(f"database {rel}: " + ("will be installed (does not exist)" if not (dest / rel).exists()
                                      else "already exists: installed as .migrated and tables are compared"))
    return plan


def apply_merge(z, man, dest):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    inbox = dest / "_migration" / stamp
    use_git = man["git"] and (dest / ".git").exists()
    if use_git:
        # our own inbox (_migration/) from an earlier install does not count as a local change
        dirty = "\n".join(l for l in git(dest, "status", "--porcelain").splitlines()
                          if l[3:].strip('"').split("/")[0] != "_migration")
        if dirty:
            die("The destination has uncommitted changes (commit or stash and repeat; if they are files the package "
                "deliberately excluded, such as cookies, there is no need to restore them: commit the deletion):\n"
                + "\n".join(dirty.splitlines()[:10]))
        git(dest, "tag", f"pre-migration-{stamp}")
        with tempfile.TemporaryDirectory() as tmp:
            safe_extract(z, "project/.git/", Path(tmp) / ".git")
            ref = f"refs/migration/{stamp}"
            git(dest, "fetch", str(Path(tmp) / ".git"), f"HEAD:{ref}")
        rel = git(dest, "rev-list", "--left-right", "--count", f"HEAD...{ref}").split()
        print(f"git: destination +{rel[0]} / package +{rel[1]} own commits")
        if int(rel[1]):
            r = subprocess.run(["git", "-C", str(dest), "-c", "user.name=migration", "-c", "user.email=local@localhost",
                                "merge", "--no-edit", ref], capture_output=True, text=True)
            if r.returncode:
                git(dest, "merge", "--abort", check=False)
                die(f"Merge conflict; aborted, no changes made. Package ref: {ref}. Compare with git diff HEAD {ref}")
            print("git: merge succeeded (to roll back: git reset --hard pre-migration-" + stamp + ")")
    for n in z.namelist():
        if not n.startswith("project/") or n.endswith("/") or n.startswith("project/.git/"):
            continue
        rel = n[len("project/"):]
        d = inside(dest, rel)
        data = z.read(n)
        if rel in man["databases"]:
            if not d.exists():
                d.parent.mkdir(parents=True, exist_ok=True); d.write_bytes(data)
            else:
                alt = d.with_name(d.stem + ".migrated" + d.suffix)
                alt.write_bytes(data)
                a, b = db_counts(d), db_counts(alt)
                diff = {t: (a.get(t), b.get(t)) for t in set(a) | set(b) if a.get(t) != b.get(t)}
                if diff:
                    print(f"database {rel}: DIFFERENT. Package copy at {alt.name}. Rows (destination, package): {diff}")
                else:
                    alt.unlink()
                    print(f"database {rel}: same tables and rows, left untouched")
        elif not d.exists():
            d.parent.mkdir(parents=True, exist_ok=True); d.write_bytes(data)
        elif hashlib.sha256(data).hexdigest() != sha(d):
            # with git too: the package may carry uncommitted changes the merge cannot bring
            t = inside(inbox, rel)
            t.parent.mkdir(parents=True, exist_ok=True); t.write_bytes(data)
            print(f"different, saved at {t}")


def deps(dest, do_install):
    req = dest / "requirements.txt"
    if req.exists():
        if do_install:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(req)])
            if r.returncode:
                die("pip install failed")
        else:
            print("dependencies: requirements.txt found (install with --install-deps or pip install -r requirements.txt)")
    if (dest / "package.json").exists():
        print("dependencies: package.json found (run npm install)")


def verify(man, dest, fresh, run_cmd=False):
    """Checks the result. On a fresh install every file must match its packed hash; on a merge the
    destination's own versions are kept on purpose, so only presence is checked. .git is git's business."""
    print("-- Verification --")
    bad = 0
    for rel, h in man["files"].items():
        if not h or rel.startswith(".git/"):
            continue
        d = dest / rel
        if not d.exists():
            print("missing:", rel); bad += 1
        elif fresh and sha(d) != h:
            print("content differs from the package:", rel); bad += 1
    for rel, tabs in man["databases"].items():
        d = dest / rel
        if d.exists():
            now = db_counts(d)
            diff = {t: (tabs[t], now.get(t)) for t in tabs if tabs[t] is not None and now.get(t) != tabs[t]}
            print(f"database {rel}: " + ("rows match" if not diff else f"DIFFERS (package, now): {diff}"))
            alt = d.with_name(d.stem + ".migrated" + d.suffix)
            bad += bool(diff) and not alt.exists()  # a kept .migrated copy is the expected outcome of a merge
        else:
            print("missing database:", rel); bad += 1
    if man.get("verify") and run_cmd:
        print(f"project verification: {man['verify']}")
        r = subprocess.run(man["verify"], shell=True, cwd=dest)
        bad += bool(r.returncode)
    print("RESULT:", "OK" if not bad else f"{bad} problem(s), see above")
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("pack"); p.add_argument("project"); p.add_argument("--out"); p.add_argument("--memory-cwd")
    p.add_argument("--apply", action="store_true")
    i = sp.add_parser("install"); i.add_argument("package"); i.add_argument("--dest", required=True)
    i.add_argument("--memory-cwd"); i.add_argument("--apply", action="store_true"); i.add_argument("--install-deps", action="store_true")
    i.add_argument("--run-verify", action="store_true", help="run the package's check command (shown in the plan)")
    a = ap.parse_args()
    try:
        if {"pack": cmd_pack, "install": cmd_install}[a.cmd](a):
            sys.exit(2)  # verification found problems
    except Stop as e:
        print("ERROR:", e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
