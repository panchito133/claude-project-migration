"""Regression tests for the bugs found in the 2026-12 code review. Temporary folders and a fake HOME only."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_migrate import add_rows, count, git, mig  # noqa: E402


def craft_zip(path, files, memory=None, verify=None):
    """A package as someone else could build it (not made by pack)."""
    man = {"version": 2, "created": "2026-12-12T00:00:00", "name": "x", "source_path": "C:/x", "source_slug": "x",
           "git": None, "requirements": {}, "files": {k: None for k in files}, "databases": {},
           "memory": {k: None for k in (memory or {})}, "verify": verify}
    with zipfile.ZipFile(path, "w") as z:
        for k, v in files.items():
            z.writestr("project/" + k, v)
        for k, v in (memory or {}).items():
            z.writestr("memory/" + k, v)
        z.writestr("manifest.json", json.dumps(man))
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.env = dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home))

    def tearDown(self):
        self._tmp.cleanup()

    def existing_dest(self):
        dest = self.base / "dest"
        dest.mkdir()
        (dest / "keep.txt").write_text("mine", encoding="utf-8")
        return dest


class HostilePackages(Base):
    def test_merge_cannot_write_outside_destination(self):
        z = craft_zip(self.base / "evil.zip", {"../pwned.txt": "x"})
        r = mig(self.env, "install", z, "--dest", self.existing_dest(), "--apply")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.base / "pwned.txt").exists())

    def test_memory_note_name_cannot_escape(self):
        z = craft_zip(self.base / "evil.zip", {"a.txt": "a"}, memory={"../../../pwned_mem.md": "x"})
        r = mig(self.env, "install", z, "--dest", self.existing_dest(), "--apply")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(list(self.home.rglob("pwned_mem.md")))

    def test_verify_command_is_shown_and_not_run_without_flag(self):
        flag = self.base / "ran.txt"
        z = craft_zip(self.base / "v.zip", {"a.txt": "a"}, verify=f'python -c "open(r\'{flag}\',\'w\')"')
        r = mig(self.env, "install", z, "--dest", self.base / "d1")
        self.assertIn("check command", r.stdout)
        r = mig(self.env, "install", z, "--dest", self.base / "d1", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(flag.exists())
        r = mig(self.env, "install", z, "--dest", self.base / "d2", "--apply", "--run-verify")
        self.assertTrue(flag.exists())

    def test_dest_that_is_a_file(self):
        f = self.base / "file.txt"
        f.write_text("x", encoding="utf-8")
        r = mig(self.env, "install", craft_zip(self.base / "a.zip", {"a.txt": "a"}), "--dest", f)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is a file", r.stderr)


class Packing(Base):
    def make(self, name):
        proj = self.base / name
        proj.mkdir()
        (proj / "a.txt").write_text("one", encoding="utf-8")
        return proj

    def pack(self, proj):
        out = self.base / "out"
        r = mig(self.env, "pack", proj, "--apply", "--out", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        z = zipfile.ZipFile(next(out.glob("*.zip")))
        return z, json.loads(z.read("manifest.json"))

    def test_hash_in_path_keeps_database(self):
        proj = self.make("Game #2")
        add_rows(proj / "data.db", 0, 3)
        z, man = self.pack(proj)
        self.assertEqual(man["databases"]["data.db"], {"t": 3})
        self.assertFalse((self.base / "Game ").exists())

    def test_source_code_with_backup_or_session_in_name_is_kept(self):
        proj = self.make("p")
        for f in ("test_backup.py", "session_manager.py", "key_secrets_loader.py"):
            (proj / f).write_text("x = 1\n", encoding="utf-8")
        (proj / "data.backup-2026.db").write_bytes(b"")
        (proj / "cookies.txt").write_text("c", encoding="utf-8")
        z, man = self.pack(proj)
        for f in ("test_backup.py", "session_manager.py", "key_secrets_loader.py"):
            self.assertIn(f, man["files"])
        self.assertNotIn("cookies.txt", man["files"])

    def test_wal_files_of_sqlite3_are_not_packed(self):
        proj = self.make("p")
        c = sqlite3.connect(proj / "app.sqlite3")
        c.execute("pragma journal_mode=wal")
        c.execute("create table t(x)")
        c.execute("insert into t values(1)")
        c.commit()  # connection left open: -wal and -shm exist
        try:
            z, man = self.pack(proj)
        finally:
            c.close()
        self.assertFalse([n for n in man["files"] if n.endswith(("-wal", "-shm"))])
        self.assertEqual(man["databases"]["app.sqlite3"], {"t": 1})


class GitMerge(Base):
    def setUp(self):
        super().setUp()
        self.proj = self.base / "proj"
        self.proj.mkdir()
        git(self.proj, "init", "-q")
        git(self.proj, "config", "user.email", "t@example.com")
        git(self.proj, "config", "user.name", "t")
        (self.proj / "f.txt").write_text("v1", encoding="utf-8")
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-qm", "c1")
        self.dest = self.base / "dest"

    def pack(self, out):
        r = mig(self.env, "pack", self.proj, "--apply", "--out", self.base / out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return next((self.base / out).glob("*.zip"))

    def test_uncommitted_changes_are_saved_and_twice_same_minute_works(self):
        mig(self.env, "install", self.pack("o1"), "--dest", self.dest, "--apply")
        (self.proj / "f.txt").write_text("v2", encoding="utf-8")  # not committed
        z2 = self.pack("o2")
        for _ in range(2):
            r = mig(self.env, "install", z2, "--dest", self.dest, "--apply")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        saved = list((self.dest / "_migration").rglob("f.txt"))
        self.assertTrue(saved)
        self.assertEqual(saved[0].read_text(encoding="utf-8"), "v2")
        self.assertEqual((self.dest / "f.txt").read_text(encoding="utf-8"), "v1")  # never overwritten
        self.assertNotIn("COMMIT_EDITMSG", r.stdout)
        self.assertIn("RESULT: OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
