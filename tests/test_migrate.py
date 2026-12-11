"""End-to-end tests for scripts/migrate.py. Run: python -m unittest discover -s tests -v
Each test uses temporary folders and a fake HOME, so it never touches your real Claude memory."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate.py"


def sh(*cmd, cwd=None, env=None):
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")


def mig(env, *args):
    return sh(sys.executable, SCRIPT, *args, env=env)


def git(cwd, *args):
    r = sh("git", *args, cwd=cwd)
    assert r.returncode == 0, r.stderr
    return r.stdout


def add_rows(db, start, end):
    c = sqlite3.connect(db)
    c.execute("create table if not exists t(x)")
    c.executemany("insert into t values(?)", [(i,) for i in range(start, end)])
    c.commit()
    c.close()


def count(db):
    c = sqlite3.connect(db)
    n = c.execute("select count(*) from t").fetchone()[0]
    c.close()
    return n


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        home = self.base / "home"
        home.mkdir()
        self.env = dict(os.environ, USERPROFILE=str(home), HOME=str(home))
        self.proj = self.base / "proj"
        self.proj.mkdir()
        git(self.proj, "init", "-q")
        git(self.proj, "config", "user.email", "t@example.com")
        git(self.proj, "config", "user.name", "t")
        (self.proj / ".gitignore").write_text("data.db\n.env\n", encoding="utf-8")
        (self.proj / "a.txt").write_text("one\n", encoding="utf-8")
        (self.proj / ".env").write_text("SECRET=1\n", encoding="utf-8")
        add_rows(self.proj / "data.db", 0, 5)
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-qm", "c1")

    def tearDown(self):
        self._tmp.cleanup()

    def pack(self, out):
        r = mig(self.env, "pack", self.proj, "--apply", "--out", out)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return next(Path(out).glob("*.zip"))

    def test_pack_dry_run_writes_nothing(self):
        out = self.base / "out"
        r = mig(self.env, "pack", self.proj, "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(out.exists())

    def test_secrets_are_never_packed(self):
        import zipfile
        z = self.pack(self.base / "out")
        names = zipfile.ZipFile(z).namelist()
        self.assertFalse([n for n in names if n.endswith(".env")])
        self.assertTrue([n for n in names if n.endswith("manifest.json")])

    def test_install_into_new_destination(self):
        z = self.pack(self.base / "out")
        dest = self.base / "dest"
        r = mig(self.env, "install", z, "--dest", dest)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(dest.exists())  # simulation
        r = mig(self.env, "install", z, "--dest", dest, "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((dest / "a.txt").read_text(encoding="utf-8").strip(), "one")
        self.assertEqual(count(dest / "data.db"), 5)
        self.assertIn("c1", git(dest, "log", "--oneline"))
        self.assertFalse((dest / ".env").exists())

    def test_install_into_existing_destination_merges_and_never_overwrites(self):
        dest = self.base / "dest"
        mig(self.env, "install", self.pack(self.base / "out1"), "--dest", dest, "--apply")
        # the source moves on: a new commit and more rows
        (self.proj / "b.txt").write_text("two\n", encoding="utf-8")
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-qm", "c2")
        add_rows(self.proj / "data.db", 5, 9)
        z2 = self.pack(self.base / "out2")
        r = mig(self.env, "install", z2, "--dest", dest, "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("c2", git(dest, "log", "--oneline"))              # history merged
        self.assertIn("pre-migration-", git(dest, "tag"))               # way back
        self.assertEqual(count(dest / "data.db"), 5)                    # existing DB untouched
        self.assertEqual(count(dest / "data.migrated.db"), 9)           # package copy kept aside

    def test_dirty_destination_is_refused(self):
        dest = self.base / "dest"
        mig(self.env, "install", self.pack(self.base / "out1"), "--dest", dest, "--apply")
        (dest / "a.txt").write_text("local edit\n", encoding="utf-8")
        r = mig(self.env, "install", self.pack(self.base / "out2"), "--dest", dest, "--apply")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((dest / "a.txt").read_text(encoding="utf-8"), "local edit\n")


if __name__ == "__main__":
    unittest.main()
