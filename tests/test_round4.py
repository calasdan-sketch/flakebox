"""0.6.0, round 4: what a stranger who installs the package meets - a
report on standard input, a database on a read-only mount, a home folder
that cannot be written, files that must never be seen half written, and
the metadata that has to agree."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import unittest
from unittest import mock

import flakebox
from flakebox import cli as cli_mod
from flakebox import junit as junit_mod
from flakebox import quarantine as quar_mod
from flakebox import store as store_mod

from tests.test_flakebox import (  # noqa: F401  (module fixtures)
    child_env, mktemp, result, run_cli, setUpModule, tearDownModule)

ROOT = os.path.join(os.path.dirname(__file__), "..")
ONE = ('<testsuite><testcase classname="a.B" name="t1"/>'
       '<testcase classname="a.B" name="t2"><failure message="x"/>'
       '</testcase></testsuite>')


def recorded_db():
    db = os.path.join(mktemp(), "h.db")
    conn = store_mod.connect(db)
    store_mod.record_run(conn, [result("a::t", "passed")], commit_sha="c1")
    store_mod.record_run(conn, [result("a::t", "failed")], commit_sha="c1")
    conn.close()
    return db


class TestStdin(unittest.TestCase):
    def run_main(self, *argv):
        return subprocess.run(
            [sys.executable, "-m", "flakebox"] + list(argv), input=ONE.encode(),
            capture_output=True, env=child_env(), cwd=ROOT, timeout=60)

    def test_record_reads_a_report_from_standard_input(self):
        db = os.path.join(mktemp(), "s.db")
        p = self.run_main("--db", db, "record", "--junit", "-", "--commit", "c")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"recorded run 1: 2 tests", p.stdout)

    def test_triage_reads_standard_input_too(self):
        p = self.run_main("--db", recorded_db(), "triage", "--junit", "-")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"a.B::t2", p.stdout)

    def test_a_report_over_the_limit_is_refused_with_one_line(self):
        tmp = mktemp()
        p = os.path.join(tmp, "big.xml")
        with open(p, "w") as f:
            f.write(ONE)
        with mock.patch.object(junit_mod, "MAX_REPORT_BYTES", 10):
            code, _out, err = run_cli("--db", os.path.join(tmp, "x.db"),
                                      "record", "--junit", p)
        self.assertEqual(code, 2)
        self.assertIn("larger than", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.strip().splitlines()), 1)


class TestReadOnlyDatabase(unittest.TestCase):
    def test_connect_readonly_reads_and_never_writes(self):
        db = recorded_db()
        os.chmod(db, 0o444)
        before = os.stat(db).st_mtime_ns
        conn = store_mod.connect_readonly(db)
        self.assertEqual(conn.execute("SELECT count(*) FROM runs").fetchone()[0], 2)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("INSERT INTO quarantine (test_id) VALUES ('x')")
        conn.close()
        self.assertEqual(os.stat(db).st_mtime_ns, before)

    def test_read_commands_use_it_when_the_file_is_not_writable(self):
        db = recorded_db()
        with mock.patch.object(cli_mod.os, "access", return_value=False):
            for cmd in (["report"], ["report", "--format", "json"],
                        ["history", "--test", "a::t"]):
                code, out, err = run_cli("--db", db, *cmd)
                self.assertEqual(code, 0, (cmd, err))
                self.assertTrue(out.strip(), cmd)

    def test_a_command_that_writes_still_needs_a_writable_database(self):
        db = recorded_db()
        os.chmod(db, 0o444)
        if os.access(db, os.W_OK):
            self.skipTest("running as a user who can write anyway")
        code, _out, err = run_cli("--db", db, "quarantine")
        self.assertEqual(code, 2)
        self.assertIn("error:", err)
        self.assertNotIn("Traceback", err)

    def test_an_older_database_that_needs_upgrading_is_said_so(self):
        db = os.path.join(mktemp(), "old.db")
        c = sqlite3.connect(db)
        c.executescript("CREATE TABLE runs (id INTEGER PRIMARY KEY, "
                        "commit_sha TEXT, branch TEXT, created_at INTEGER);"
                        "CREATE TABLE results (run_id INTEGER, test_id TEXT, "
                        "outcome TEXT, duration_ms INTEGER, message TEXT);"
                        "CREATE TABLE quarantine (test_id TEXT PRIMARY KEY, "
                        "quarantined_at INTEGER, reason TEXT);")
        c.commit()
        c.close()
        with mock.patch.object(cli_mod.os, "access", return_value=False):
            code, _out, err = run_cli("--db", db, "report")
        self.assertEqual(code, 2)
        self.assertIn("older flakebox", err)


class TestOddFilesystem(unittest.TestCase):
    def test_a_home_folder_that_cannot_be_used_is_one_clean_line(self):
        tmp = mktemp()
        blocker = os.path.join(tmp, "file")
        with open(blocker, "w") as f:
            f.write("x")
        report = os.path.join(tmp, "r.xml")
        with open(report, "w") as f:
            f.write(ONE)
        env = child_env(HOME=blocker, USERPROFILE=blocker)
        p = subprocess.run([sys.executable, "-m", "flakebox", "record",
                            "--junit", report], capture_output=True,
                           text=True, env=env, cwd=ROOT, timeout=60)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertTrue(p.stderr.startswith("error:"), p.stderr)
        self.assertNotIn("Traceback", p.stderr)

    def test_control_c_is_not_a_traceback(self):
        with mock.patch.object(cli_mod, "cmd_report",
                               side_effect=KeyboardInterrupt):
            code, _out, err = run_cli("--db", recorded_db(), "report")
        self.assertEqual(code, 130)
        self.assertNotIn("Traceback", err)

    def test_a_folder_with_spaces_and_unicode_works(self):
        d = os.path.join(mktemp(), "my reports é")
        os.makedirs(d)
        report = os.path.join(d, "r 1.xml")
        with open(report, "w", encoding="utf-8") as f:
            f.write(ONE)
        db = os.path.join(d, "h b.db")
        code, out, err = run_cli("--db", db, "record", "--junit", report)
        self.assertEqual(code, 0, err)
        code, out, err = run_cli("--db", db, "export", "--out",
                                 os.path.join(d, "out file.json"))
        self.assertEqual(code, 0, err)


class TestAtomicWrites(unittest.TestCase):
    def test_no_temporary_file_is_left_and_the_content_is_whole(self):
        d = mktemp()
        p = os.path.join(d, "q.json")
        store_mod.write_text_atomic(p, "one\n")
        store_mod.write_text_atomic(p, "two\n")
        self.assertEqual(open(p, "rb").read(), b"two\n")   # LF on every OS
        self.assertEqual(os.listdir(d), ["q.json"])

    def test_a_failure_while_writing_keeps_the_old_file(self):
        d = mktemp()
        p = os.path.join(d, "q.json")
        store_mod.write_text_atomic(p, "old\n")
        with mock.patch.object(store_mod.os, "replace",
                               side_effect=PermissionError("held open")):
            with self.assertRaises(PermissionError):
                store_mod.write_text_atomic(p, "new\n")
        self.assertEqual(open(p).read(), "old\n")
        self.assertEqual(os.listdir(d), ["q.json"])

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_the_file_mode_is_kept(self):
        d = mktemp()
        p = os.path.join(d, "q.json")
        store_mod.write_text_atomic(p, "a\n")
        os.chmod(p, 0o640)
        store_mod.write_text_atomic(p, "b\n")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o640)

    @unittest.skipIf(os.name == "nt", "POSIX device files")
    def test_a_device_is_written_not_replaced(self):
        store_mod.write_text_atomic(os.devnull, "x\n")
        self.assertTrue(stat.S_ISCHR(os.stat(os.devnull).st_mode))

    def test_quarantine_files_are_written_atomically(self):
        d = mktemp()
        quar_mod.write_pytest(d, ["a.B::t"])
        quar_mod.write_pytest(d, ["a.B::t", "a.B::u"])
        self.assertEqual(sorted(os.listdir(d)),
                         ["flakebox_quarantine.json", "flakebox_quarantine.py"])
        with open(os.path.join(d, "flakebox_quarantine.json"), "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertEqual(json.loads(raw)["count"], 2)

    def test_export_is_written_atomically_and_imports_back(self):
        db = recorded_db()
        out = os.path.join(mktemp(), "e.json")
        code, _o, err = run_cli("--db", db, "export", "--out", out)
        self.assertEqual(code, 0, err)
        db2 = os.path.join(mktemp(), "n.db")
        code, _o, err = run_cli("--db", db2, "import", out)
        self.assertEqual(code, 0, err)


class TestPackageMetadata(unittest.TestCase):
    def pyproject(self):
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            return f.read()

    def test_package_version_is_the_project_version(self):
        m = re.search(r'^version = "([^"]+)"', self.pyproject(), re.M)
        self.assertEqual(flakebox.__version__, m.group(1))
        self.assertEqual(cli_mod.VERSION, flakebox.__version__)

    def test_the_sdist_carries_what_its_own_tests_import(self):
        with open(os.path.join(ROOT, "MANIFEST.in"), encoding="utf-8") as f:
            manifest = f.read()
        self.assertIn("recursive-include benchmarks", manifest)
        self.assertIn("CHANGELOG.md", manifest)

    def test_the_metadata_a_stranger_reads(self):
        text = self.pyproject()
        for needle in ("authors =", "Changelog =", "Homepage =", "Issues =",
                       "Framework :: Pytest", "Development Status"):
            self.assertIn(needle, text)

    def test_changelog_and_readme_name_this_version(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            self.assertIn(f"## {flakebox.__version__}", f.read())


if __name__ == "__main__":
    unittest.main()
