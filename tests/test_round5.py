"""0.6.0, round 5: the checks earlier rounds did not use - properties over
random inputs (seeded, so a failure repeats), an upgrade from a database
written by flakebox 0.4.5, golden files for every output format, the
quarantine plugin under pytest-xdist, the new commands (`doctor`,
`report --format github`, a bisect line), and the author line."""

from __future__ import annotations

import json
import math
import os
import random
import shutil
import sqlite3
import string
import subprocess
import sys
import unittest

import flakebox
from flakebox import cli as cli_mod
from flakebox import detect as detect_mod
from flakebox import quarantine as quar_mod
from flakebox import stat as stat_mod
from flakebox import store as store_mod

from tests.test_flakebox import (  # noqa: F401  (module fixtures)
    child_env, exec_plugin, mktemp, result, run_cli, setUpModule,
    tearDownModule, _Item)

ROOT = os.path.join(os.path.dirname(__file__), "..")
GOLDEN = os.path.join(os.path.dirname(__file__), "golden")
AUTHOR = "Calas Automations Inc."


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


# --------------------------------------------------------------------------
# the author line
# --------------------------------------------------------------------------


class TestAuthor(unittest.TestCase):
    def test_the_author_is_the_company_everywhere(self):
        self.assertEqual(flakebox.__author__, AUTHOR)
        text = read("pyproject.toml")
        self.assertIn('authors = [{ name = "%s" }]' % AUTHOR, text)
        self.assertNotIn("maintainers", text)   # none: no invented person
        self.assertNotRegex(text, r"(?i)email\s*=")  # and no invented email
        self.assertIn("Copyright (c) 2026 %s" % AUTHOR, read("LICENSE"))

    def test_no_personal_name_is_used_as_an_author_label(self):
        for name in ("README.md", "CHANGELOG.md", "pyproject.toml",
                     "LICENSE", os.path.join("flakebox", "cli.py"),
                     os.path.join("flakebox", "__init__.py")):
            text = read(name)
            self.assertNotRegex(text, r"(?i)dan\s+calas|DC Enterprises")


# --------------------------------------------------------------------------
# properties: statistics
# --------------------------------------------------------------------------


class TestStatProperties(unittest.TestCase):
    def test_wilson_is_the_inverted_score_test(self):
        """Reference: the Wilson interval is exactly the set of rates p for
        which the score statistic (k/n - p) / sqrt(p(1-p)/n) is within
        +-z. Checked on 2,000 random (k, n)."""
        rng = random.Random(51)
        for _ in range(2000):
            n = rng.randint(1, 400)
            k = rng.randint(0, n)
            low, high = stat_mod.wilson(k, n)
            p = k / n
            self.assertTrue(0.0 <= low <= p <= high <= 1.0, (k, n))
            for edge in (low, high):
                if 0.0 < edge < 1.0:
                    score = (p - edge) / math.sqrt(edge * (1 - edge) / n)
                    self.assertAlmostEqual(abs(score), stat_mod.Z95,
                                           places=5, msg=(k, n, edge))
            # the mirror image: failures and passes swapped
            m_low, m_high = stat_mod.wilson(n - k, n)
            self.assertAlmostEqual(1 - high, m_low, places=9)
            self.assertAlmostEqual(1 - low, m_high, places=9)

    def test_wilson_edges_are_exact(self):
        """A failure rate of exactly 0% or 100% sits ON its interval's
        edge, not 1e-16 inside it (0.9999999999999999 before round 5)."""
        for n in (1, 2, 7, 50, 276, 5000):
            self.assertEqual(stat_mod.wilson(0, n)[0], 0.0)
            self.assertEqual(stat_mod.wilson(n, n)[1], 1.0)
        self.assertEqual(stat_mod.wilson(0, 0), (0.0, 1.0))

    def test_the_interval_narrows_as_evidence_grows(self):
        for rate in (0.1, 0.5, 0.9):
            widths = []
            for n in (10, 40, 160, 640):
                low, high = stat_mod.wilson(round(rate * n), n)
                widths.append(high - low)
            self.assertEqual(widths, sorted(widths, reverse=True))

    def test_change_point_does_not_care_which_outcome_is_called_failure(self):
        rng = random.Random(52)
        for _ in range(2000):
            n = rng.randint(0, 70)
            p = rng.choice([0.05, 0.3, 0.6])
            series = [1 if rng.random() < p else 0 for _ in range(n)]
            a = stat_mod.change_point(series)
            b = stat_mod.change_point([1 - x for x in series])
            self.assertEqual(a is None, b is None, series)
            if a:
                self.assertEqual(a["at"], b["at"])
                self.assertAlmostEqual(a["lr"], b["lr"], places=9)
                self.assertGreaterEqual(a["at"], stat_mod.MIN_BEFORE)
                self.assertGreaterEqual(len(series) - a["at"],
                                        stat_mod.MIN_AFTER)
                self.assertGreaterEqual(a["lr"], stat_mod.CHANGE_LR)
                head, tail = series[:a["at"]], series[a["at"]:]
                self.assertAlmostEqual(a["before"], sum(head) / len(head))
                self.assertAlmostEqual(a["after"], sum(tail) / len(tail))

    def test_a_clean_step_is_found_at_the_step(self):
        for good in (8, 20, 45):
            for bad in (5, 9, 30):
                cp = stat_mod.change_point([0] * good + [1] * bad)
                self.assertEqual(cp["at"], good, (good, bad))

    def test_one_early_failure_is_not_a_step(self):
        """A single failure at the very start of a long clean history is
        noise, not "the rate changed at run 1": a step needs MIN_BEFORE
        runs on the old side. (Found by the mutation check: nothing
        pinned MIN_BEFORE.)"""
        self.assertIsNone(stat_mod.change_point([1] + [0] * 200))
        self.assertIsNone(stat_mod.change_point([0] * 200 + [1]))

    def test_runs_to_catch_really_reaches_the_confidence(self):
        for rate in (0.01, 0.05, 0.2, 0.5, 0.9):
            n = stat_mod.runs_to_catch(rate)
            self.assertGreaterEqual(1 - (1 - rate) ** n, 0.95)
            if n > 1:
                self.assertLess(1 - (1 - rate) ** (n - 1), 0.95)


# --------------------------------------------------------------------------
# properties: detection
# --------------------------------------------------------------------------


class TestDetectProperties(unittest.TestCase):
    KEYS = ("runs", "passes", "failures", "pass_streak", "status",
            "flake_rate", "same_commit_flips", "same_run_flips")

    def test_skipped_runs_are_never_evidence(self):
        """Sprinkle skips anywhere into a history: the verdict, counts and
        streak are unchanged."""
        rng = random.Random(53)
        outcomes = ["passed", "failed", "error", "passed_on_rerun"]
        for _ in range(1500):
            n = rng.randint(0, 40)
            base = [rng.choice(outcomes) for _ in range(n)]
            commits = [f"c{i % 7}" for i in range(n)]
            want = detect_mod.stats(base, 10, commits=commits)
            mixed, mixed_commits = [], []
            for o, c in zip(base, commits):
                if rng.random() < 0.3:
                    mixed.append("skipped")
                    mixed_commits.append("cx")
                mixed.append(o)
                mixed_commits.append(c)
            got = detect_mod.stats(mixed, 10, commits=mixed_commits)
            for key in self.KEYS:
                self.assertEqual(want[key], got[key], (key, base, mixed))

    def test_an_unknown_outcome_is_no_evidence_either(self):
        base = ["passed", "failed"] * 5
        with_noise = ["weird", "passed", "failed", "xyz"] + base[2:] + ["?"]
        a = detect_mod.stats(base)
        b = detect_mod.stats(["passed", "failed"] + base[2:])
        self.assertEqual(a["status"], b["status"])
        c = detect_mod.stats(with_noise)
        self.assertEqual(c["runs"], len(base))

    def test_failure_signature_is_stable_and_short(self):
        rng = random.Random(54)
        alphabet = string.ascii_letters + string.digits + " :.,%_-/[]()=\tµ"
        for _ in range(4000):
            msg = "".join(rng.choice(alphabet)
                          for _ in range(rng.randint(0, 120)))
            sig = detect_mod.failure_signature(msg)
            self.assertLessEqual(len(sig), 160)
            self.assertEqual(sig, sig.strip())
            self.assertNotIn("\n", sig)
            # a short message folds to a fixed point
            self.assertEqual(detect_mod.failure_signature(sig), sig, msg)

    def test_a_cut_signature_never_ends_in_a_space(self):
        # 159 letters, a space, then more: the 160-character cut used to
        # leave "aaa... " with a trailing space
        sig = detect_mod.failure_signature("a" * 159 + " tail")
        self.assertEqual(sig, "a" * 159)

    def test_the_order_runs_are_recorded_in_changes_no_verdict(self):
        """Shuffle the order rows are inserted; created_at decides what is
        newest, so the report is byte-identical."""
        rng = random.Random(55)
        rows = []
        for i in range(24):
            rows.append((i, [("pkg::a", "failed" if i % 3 == 0 else "passed"),
                             ("pkg::b", "passed" if i < 12 else "failed"),
                             ("pkg::c", "passed")]))
        reports = set()
        for _ in range(4):
            rng.shuffle(rows)
            db = os.path.join(mktemp(), "o.db")
            conn = store_mod.connect(db)
            for i, rs in rows:
                store_mod.record_run(
                    conn, [result(t, o) for t, o in rs],
                    commit_sha=f"c{i}", created_at=1_700_000_000 + i * 60)
            conn.close()
            code, out, _ = run_cli("--db", db, "report", "--format", "json")
            self.assertEqual(code, 0)
            reports.add(out)
        self.assertEqual(len(reports), 1)

    def test_export_then_import_reproduces_the_report(self):
        rng = random.Random(56)
        src = os.path.join(mktemp(), "s.db")
        conn = store_mod.connect(src)
        for i in range(30):
            store_mod.record_run(
                conn,
                [result(f"m::t{j}", rng.choice(["passed", "passed", "failed"]))
                 for j in range(8)],
                commit_sha=f"c{i}", branch="main",
                created_at=1_700_000_000 + i * 60)
        conn.close()
        out_file = os.path.join(mktemp(), "x.json")
        self.assertEqual(run_cli("--db", src, "export", "--out", out_file)[0],
                         0)
        dst = os.path.join(mktemp(), "d.db")
        self.assertEqual(run_cli("--db", dst, "import", out_file)[0], 0)
        a = run_cli("--db", src, "report", "--format", "json")[1]
        b = run_cli("--db", dst, "report", "--format", "json")[1]
        self.assertEqual(a, b)


# --------------------------------------------------------------------------
# properties: the generated pytest plugin
# --------------------------------------------------------------------------


class TestPluginProperties(unittest.TestCase):
    def test_both_spellings_of_a_test_match_and_neighbours_do_not(self):
        rng = random.Random(57)
        word = lambda: "".join(rng.choice("abcdefgh")  # noqa: E731
                               for _ in range(rng.randint(2, 6)))
        for _ in range(150):
            pkg = [word() for _ in range(rng.randint(0, 3))]
            mod = "test_" + word()
            cls = rng.choice([None, "Test" + word().capitalize()])
            name = "test_" + word() + rng.choice(["", "[1]", "[a-b]"])
            junit_id = ".".join(pkg + [mod] + ([cls] if cls else [])) \
                + "::" + name
            node_id = "/".join(pkg + [mod]) + ".py::" \
                + (cls + "::" if cls else "") + name
            ns = exec_plugin(mktemp(), [junit_id])
            items = [_Item(node_id), _Item(node_id + "x"),
                     _Item(node_id.replace("test_", "tesr_", 1))]
            ns["pytest_collection_modifyitems"](items)
            self.assertEqual(len(items[0].markers), 1, (junit_id, node_id))
            self.assertEqual(items[1].markers, [])
            self.assertEqual(items[2].markers, [])

    def test_pytest_nodeid_never_raises_on_junk(self):
        rng = random.Random(58)
        alphabet = string.ascii_letters + string.digits + ":./\\[]- \t‮"
        for _ in range(5000):
            junk = "".join(rng.choice(alphabet)
                           for _ in range(rng.randint(0, 80)))
            self.assertIsInstance(quar_mod.pytest_nodeid(junk), str)

    def test_a_damaged_quarantine_file_stops_the_run_with_one_line(self):
        try:
            import pytest
        except ImportError:                       # pragma: no cover
            self.skipTest("pytest is not installed")
        tmp = mktemp()
        quar_mod.write_pytest(tmp, ["m::t"])
        plugin = os.path.join(tmp, "flakebox_quarantine.py")
        for bad in ("{broken", '{"tests": [1, 2]}', '{"nothing": []}', ""):
            with open(os.path.join(tmp, "flakebox_quarantine.json"), "w",
                      encoding="utf-8") as f:
                f.write(bad)
            ns = {"__file__": plugin}
            with open(plugin, encoding="utf-8") as f:
                code = compile(f.read(), plugin, "exec")
            with self.assertRaises(pytest.UsageError) as ctx:
                exec(code, ns)
            self.assertIn("flakebox quarantine --format pytest",
                          str(ctx.exception))

    def test_the_summary_still_lists_quarantined_tests_without_collection(self):
        """pytest-xdist collects in worker processes: the process that
        prints the summary marked nothing. The list is rebuilt from the
        finished reports (skipped, xfailed, or an expired id that ran)."""
        ns = exec_plugin(mktemp(), ["m.T::test_a", "m.T::test_old"])
        ns["ENTRIES"]["m.T::test_old"] = {"expires_at": 1}

        class Rep:
            def __init__(self, nodeid, longrepr="", wasxfail=None):
                self.nodeid, self.longrepr = nodeid, longrepr
                if wasxfail is not None:
                    self.wasxfail = wasxfail

        class Out:
            stats = {
                "skipped": [Rep("m.py::T::test_a",
                                ("m.py", 3, "Skipped: " + quar_mod.REASON))],
                "passed": [Rep("m.py::T::test_old"), Rep("m.py::T::test_b")],
            }

            def __init__(self):
                self.lines = []

            def write_sep(self, _c, title):
                self.lines.append("== " + title)

            def write_line(self, text):
                self.lines.append(text)

        out = Out()
        ns["pytest_terminal_summary"](out)
        text = "\n".join(out.lines)
        self.assertIn("1 test(s) were skipped", text)
        self.assertIn("m.py::T::test_a", text)
        self.assertIn("EXPIRED quarantine", text)
        self.assertIn("m.T::test_old", text)
        self.assertNotIn("test_b", text)
        # xfail mode finds its tests by the xfail reason
        ns = exec_plugin(mktemp(), ["m.T::test_a"], mode="xfail")
        out = Out()
        out.stats = {"xfailed": [Rep("m.py::T::test_a",
                                     wasxfail=quar_mod.REASON)]}
        ns["pytest_terminal_summary"](out)
        self.assertIn("ran as xfail", "\n".join(out.lines))

    def test_a_real_xdist_run_prints_the_quarantine_summary(self):
        try:
            import pytest  # noqa: F401
            import xdist  # noqa: F401
        except ImportError:
            self.skipTest("pytest-xdist is not installed")
        tmp = mktemp()
        os.makedirs(os.path.join(tmp, "tests"))
        with open(os.path.join(tmp, "tests", "test_a.py"), "w") as f:
            f.write("def test_ok(): pass\n"
                    "def test_flaky(): assert False\n")
        quar_mod.write_pytest(tmp, ["tests.test_a::test_flaky"])
        for extra in ([], ["-n", "2"]):
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-p", "flakebox_quarantine",
                 "-q", "-p", "no:cacheprovider"] + extra,
                cwd=tmp, capture_output=True, text=True, timeout=180,
                env=child_env())
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("were skipped because they are quarantined",
                          proc.stdout, extra)


# --------------------------------------------------------------------------
# an upgrade from flakebox 0.4.5 (registry version at the time of writing)
# --------------------------------------------------------------------------

# The 0.4.5 schema, copied from a database that release created.
OLD_SCHEMA = """
CREATE TABLE quarantine (
    test_id TEXT PRIMARY KEY, quarantined_at INTEGER, reason TEXT);
CREATE TABLE results (
    run_id INTEGER, test_id TEXT, outcome TEXT, duration_ms INTEGER,
    message TEXT);
CREATE TABLE runs (
    id INTEGER PRIMARY KEY, commit_sha TEXT, branch TEXT,
    created_at INTEGER, report_sha TEXT);
CREATE INDEX idx_results_test ON results(test_id);
CREATE INDEX idx_results_run ON results(run_id);
"""


def old_history():
    """12 runs: `flaky` alternates, `broke` passes 8 times then fails 4,
    `steady` always passes, `quarantined` was quarantined by 0.4.5."""
    runs = []
    for i in range(12):
        runs.append((i + 1, f"c{i}", "main", 1_700_000_000 + i * 60,
                     f"sha{i:02d}", [
                         ("p.m::flaky", "failed" if i % 2 else "passed", 5,
                          "boom 17" if i % 2 else ""),
                         ("p.m::broke", "failed" if i >= 8 else "passed", 5,
                          "bad" if i >= 8 else ""),
                         ("p.m::steady", "passed", 5, ""),
                     ]))
    return runs


def make_old_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    for rid, commit, branch, at, sha, results in old_history():
        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?)",
                     (rid, commit, branch, at, sha))
        conn.executemany("INSERT INTO results VALUES (?,?,?,?,?)",
                         [(rid,) + r for r in results])
    conn.execute("INSERT INTO quarantine VALUES (?,?,?)",
                 ("p.m::flaky", 1_700_000_999, "auto: flaky"))
    conn.commit()
    conn.close()


class TestUpgradeFromOldRelease(unittest.TestCase):
    def test_a_database_from_0_4_5_is_read_and_judged(self):
        db = os.path.join(mktemp(), "old.db")
        make_old_db(db)
        code, out, err = run_cli("--db", db, "report", "--format", "json")
        self.assertEqual(code, 0, err)
        a = json.loads(out)
        self.assertEqual([s["test_id"] for s in a["flaky"]], ["p.m::flaky"])
        self.assertTrue(a["flaky"][0]["quarantined"])
        self.assertEqual([s["test_id"] for s in a["regressed"]],
                         ["p.m::broke"])
        self.assertEqual(a["regressed"][0]["change"]["first_bad_commit"], "c8")
        self.assertEqual(a["regressed"][0]["change"]["last_good_commit"], "c7")

    def test_old_runs_are_kept_when_new_ones_are_added(self):
        db = os.path.join(mktemp(), "old.db")
        make_old_db(db)
        xml = os.path.join(mktemp(), "r.xml")
        with open(xml, "w") as f:
            f.write('<testsuite><testcase classname="p.m" name="flaky"/>'
                    '</testsuite>')
        self.assertEqual(run_cli("--db", db, "record", "--junit", xml,
                                 "--commit", "c12")[0], 0)
        conn = sqlite3.connect(db)
        try:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM runs").fetchone()[0], 13)
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM results").fetchone()[0], 12 * 3 + 1)
            self.assertEqual(conn.execute(
                "SELECT reason FROM quarantine").fetchone()[0],
                "auto: flaky")
        finally:
            conn.close()

    def test_an_export_from_0_4_5_imports(self):
        old_export = {
            "flakebox_export": 1,
            "runs": [{"commit": c, "branch": "main", "created_at": at,
                      "report_sha": sha,
                      "results": [list(r) for r in results]}
                     for _, c, _, at, sha, results in old_history()],
            "quarantine": [{"test_id": "p.m::flaky",
                            "quarantined_at": 1_700_000_999,
                            "reason": "auto: flaky"}],
        }
        path = os.path.join(mktemp(), "old.json")
        with open(path, "w") as f:
            json.dump(old_export, f)
        db = os.path.join(mktemp(), "n.db")
        code, out, err = run_cli("--db", db, "import", path)
        self.assertEqual(code, 0, err)
        self.assertIn("imported 12 run(s)", out)
        self.assertIn("1 new quarantine", out)
        again = run_cli("--db", db, "import", path)[1]
        self.assertIn("imported 0 run(s), skipped 12", again)

    def test_the_upgraded_database_still_opens_in_0_4_5(self):
        """Documented: the new columns are added in place and the old
        columns are untouched, so a rollback keeps working. Checked here
        by the columns; the real 0.4.5 wheel was run against such a file
        when this was written (docs/ROUND5.md)."""
        db = os.path.join(mktemp(), "old.db")
        make_old_db(db)
        run_cli("--db", db, "report")
        conn = sqlite3.connect(db)
        try:
            runs = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
            res = {r[1] for r in conn.execute("PRAGMA table_info(results)")}
            quar = {r[1] for r in conn.execute(
                "PRAGMA table_info(quarantine)")}
        finally:
            conn.close()
        self.assertTrue({"id", "commit_sha", "branch", "created_at",
                         "report_sha"} <= runs)
        self.assertTrue({"run_id", "test_id", "outcome", "duration_ms",
                         "message"} <= res)
        self.assertTrue({"test_id", "quarantined_at", "reason"} <= quar)


# --------------------------------------------------------------------------
# the new commands
# --------------------------------------------------------------------------


def regression_stats(good="c7", bad="c8"):
    return {"change": {"last_good_commit": good, "first_bad_commit": bad}}


class TestBisectLine(unittest.TestCase):
    def test_the_command_names_bad_then_good(self):
        self.assertEqual(cli_mod._bisect_cmd(regression_stats()),
                         "git bisect start c8 c7 --")

    def test_a_commit_that_git_would_read_as_an_option_is_refused(self):
        for bad in ("--output=x", "-x"):
            self.assertIsNone(cli_mod._bisect_cmd(regression_stats(bad=bad)))
            self.assertIsNone(cli_mod._bisect_cmd(regression_stats(good=bad)))

    def test_an_unquotable_commit_gets_no_command(self):
        for value in ("c1\x1b[2J", "a|b", "a`b", "c‮1"):
            self.assertIsNone(cli_mod._bisect_cmd(
                regression_stats(bad=value)), value)

    def test_a_shell_metacharacter_is_quoted(self):
        cmd = cli_mod._bisect_cmd(regression_stats(bad="a;rm -rf x"))
        self.assertEqual(cmd, "git bisect start 'a;rm -rf x' c7 --")

    def test_no_span_no_command(self):
        self.assertIsNone(cli_mod._bisect_cmd({"change": {}}))
        self.assertIsNone(cli_mod._bisect_cmd({}))
        self.assertIsNone(cli_mod._bisect_cmd(regression_stats(good=None)))


def golden_db(tmp: str) -> str:
    """A fixed history: every status the report can print, hostile text
    included. Times and commits are fixed, so the output is repeatable."""
    db = os.path.join(tmp, "g.db")
    conn = store_mod.connect(db)
    for i in range(30):
        rs = [
            result("tests.a.TestA::test_stable", "passed"),
            result("tests.a.TestA::test_scatter",
                   "failed" if i % 4 == 0 else "passed"),
            result("tests.a.TestA::test_step",
                   "failed" if i >= 22 else "passed"),
            result("tests.a.TestA::test_dead", "failed"),
            result("tests.a.TestA::test_evil|`\x1b[2J‮",
                   "failed" if i % 5 == 0 else "passed"),
        ]
        rs[1]["message"] = "timeout after %d.%ds" % (30 + i, i)
        rs[2]["message"] = "AssertionError: assert 500 == 200"
        rs[3]["message"] = "ImportError: no module named x"
        rs[4]["message"] = "::error::pwned %0A\nline2"
        store_mod.record_run(conn, rs, commit_sha=f"c{i:02d}",
                             branch="main", created_at=1_700_000_000 + i * 60)
    conn.close()
    return db


def golden(name: str, actual: str, test: unittest.TestCase):
    path = os.path.join(GOLDEN, name)
    if os.environ.get("FLAKEBOX_UPDATE_GOLDEN") == "1":
        os.makedirs(GOLDEN, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(actual)
    with open(path, encoding="utf-8", newline="") as f:
        expected = f.read()
    test.assertEqual(
        actual, expected,
        "golden file %s differs; if the change is intended, run with "
        "FLAKEBOX_UPDATE_GOLDEN=1 and review the diff" % name)


class TestGoldenOutputs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = golden_db(mktemp())

    def cli(self, *argv):
        code, out, err = run_cli("--db", self.db, *argv)
        self.assertEqual(code, 0, err)
        return out.replace(self.db, "DB")

    def test_report_markdown(self):
        golden("report.md", self.cli("report"), self)

    def test_report_json(self):
        golden("report.json", self.cli("report", "--format", "json"), self)

    def test_report_github(self):
        golden("report.github.txt", self.cli("report", "--format", "github"),
               self)

    def test_history(self):
        golden("history.md", self.cli("history", "--test",
                                      "tests.a.TestA::test_step"), self)

    def test_triage_text(self):
        xml = os.path.join(mktemp(), "r.xml")
        with open(xml, "w") as f:
            f.write('<testsuite><testcase classname="tests.a.TestA" '
                    'name="test_scatter"><failure message="timeout after '
                    '33.1s"/></testcase></testsuite>')
        golden("triage.md", self.cli("triage", "--junit", xml), self)

    def cli_on_copy(self, *argv):
        """quarantine writes to the database (with the time): run it on a
        copy so the other goldens never see it."""
        copy = os.path.join(mktemp(), "copy.db")
        shutil.copyfile(self.db, copy)
        code, out, err = run_cli("--db", copy, *argv)
        self.assertEqual(code, 0, err)
        return out

    def test_quarantine_json(self):
        golden("quarantine.json", self.cli_on_copy(
            "quarantine", "--format", "json", "--expires-days", "0"), self)

    def test_deselect_line(self):
        golden("deselect.txt", self.cli_on_copy(
            "quarantine", "--format", "deselect", "--expires-days", "0"),
            self)

    def test_pytest_plugin_file_and_data(self):
        out = mktemp()
        self.cli_on_copy("quarantine", "--format", "pytest", "-o", out,
                         "--expires-days", "0")
        with open(os.path.join(out, "flakebox_quarantine.json"),
                  encoding="utf-8", newline="") as f:
            golden("quarantine_plugin.json", f.read(), self)

    def test_export(self):
        out = os.path.join(mktemp(), "e.json")
        self.cli("export", "--out", out)
        with open(out, encoding="utf-8") as f:
            golden("export.json", f.read(), self)


class TestGithubAnnotations(unittest.TestCase):
    def lines(self):
        db = golden_db(mktemp())
        code, out, err = run_cli("--db", db, "report", "--format", "github")
        self.assertEqual(code, 0, err)
        return out.splitlines()

    def test_one_command_per_finding_and_none_can_be_forged(self):
        lines = self.lines()
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"^::(warning|error) title=[^:,]+::")
            self.assertNotIn("\x1b", line)
            self.assertNotIn("‮", line)
        # the hostile message ("::error::pwned" plus a newline) did not
        # start a command of its own
        self.assertEqual(sum(ln.startswith("::error::pwned") for ln in lines), 0)

    def test_escaping_follows_the_runner_rules(self):
        # CR and LF are already shown as visible escapes by safe.text, so
        # a message can never end the command; `%` is still escaped
        self.assertEqual(cli_mod._gh_data("50%\r\nnext"),
                         "50%25\\x0d\\x0anext")
        self.assertEqual(cli_mod._gh_prop("a:b,c"), "a%3Ab%2Cc")

    def test_an_empty_report_prints_nothing(self):
        db = os.path.join(mktemp(), "e.db")
        store_mod.connect(db).close()
        code, out, _ = run_cli("--db", db, "report", "--format", "github")
        self.assertEqual((code, out), (0, ""))


class TestDoctor(unittest.TestCase):
    def test_a_missing_database_is_fine_and_is_not_created(self):
        folder = mktemp()
        db = os.path.join(folder, "sub", "h.db")
        code, out, _ = run_cli("--db", db, "doctor")
        self.assertEqual(code, 0)
        self.assertIn("does not exist yet", out)
        self.assertFalse(os.path.exists(os.path.dirname(db)))

    def test_a_good_database_is_summarised(self):
        db = golden_db(mktemp())
        code, out, _ = run_cli("--db", db, "doctor", "--format", "json")
        self.assertEqual(code, 0)
        checks = {c["name"]: c for c in json.loads(out)}
        self.assertIn("30 run(s)", checks["database"]["detail"])
        self.assertEqual(checks["flakebox"]["detail"], flakebox.__version__)

    def test_a_file_that_is_not_a_database_exits_1(self):
        path = os.path.join(mktemp(), "notes.txt")
        with open(path, "w") as f:
            f.write("hello, this is not sqlite")
        code, out, _ = run_cli("--db", path, "doctor")
        self.assertEqual(code, 1)
        self.assertIn("FAIL database", out)

    def test_a_folder_exits_1_and_says_so(self):
        code, out, _ = run_cli("--db", mktemp(), "doctor")
        self.assertEqual(code, 1)
        self.assertIn("is a folder", out)

    def test_an_empty_file_exits_1(self):
        path = os.path.join(mktemp(), "empty.db")
        open(path, "w").close()
        self.assertEqual(run_cli("--db", path, "doctor")[0], 1)

    def test_doctor_changes_nothing_on_an_old_database(self):
        db = os.path.join(mktemp(), "old.db")
        make_old_db(db)
        with open(db, "rb") as f:
            before = f.read()
        code, out, _ = run_cli("--db", db, "doctor")
        with open(db, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(code, 0)
        self.assertIn("older flakebox", out)

    def test_hostile_path_is_printed_safely(self):
        db = os.path.join(mktemp(), "x\x1b[2Jy.db")
        out = run_cli("--db", db, "doctor")[1]
        self.assertNotIn("\x1b", out)


class TestMetadata(unittest.TestCase):
    def test_golden_files_ship_in_the_sdist(self):
        self.assertIn("tests/golden", read("MANIFEST.in"))


if __name__ == "__main__":
    unittest.main()
