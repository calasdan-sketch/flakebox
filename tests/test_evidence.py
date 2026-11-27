"""0.5: flake evidence (flips, same-commit retries, Wilson range,
--min-evidence) and surefire flakyFailure ingestion."""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flakebox import cli as cli_mod  # noqa: E402
from flakebox import detect as detect_mod  # noqa: E402
from flakebox import junit as junit_mod  # noqa: E402
from flakebox import store as store_mod  # noqa: E402


def res(tid, outcome):
    return {"test_id": tid, "outcome": outcome, "duration_ms": 1,
            "message": ""}


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_mod.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def db_with(sequences, same_commit=False):
    """:memory: DB; sequences = {test_id: [outcome oldest..newest]}.
    One run per position, a distinct commit each unless same_commit."""
    conn = store_mod.connect(":memory:")
    n = max(len(v) for v in sequences.values())
    for k in range(n):
        rows = [res(t, v[k]) for t, v in sequences.items() if k < len(v)]
        store_mod.record_run(conn, rows,
                             commit_sha="same" if same_commit else f"c{k}",
                             created_at=1000 + k)
    return conn


P, F = "passed", "failed"


class TestWilson(unittest.TestCase):
    def test_known_values(self):
        lo, hi = detect_mod.wilson(1, 5)
        self.assertAlmostEqual(lo, 0.036, places=2)
        self.assertAlmostEqual(hi, 0.624, places=2)
        lo, hi = detect_mod.wilson(10, 100)
        self.assertAlmostEqual(lo, 0.055, places=2)
        self.assertAlmostEqual(hi, 0.174, places=2)

    def test_edges_stay_inside_0_1(self):
        self.assertEqual(detect_mod.wilson(0, 0), (0.0, 0.0))
        lo, hi = detect_mod.wilson(0, 5)
        self.assertEqual(lo, 0.0)
        self.assertGreater(hi, 0.0)
        lo, hi = detect_mod.wilson(5, 5)
        self.assertEqual(hi, 1.0)
        self.assertLess(lo, 1.0)

    def test_more_runs_narrow_the_range(self):
        def w(n):
            r = detect_mod.wilson(n // 5, n)
            return r[1] - r[0]

        self.assertGreater(w(10), w(100))
        self.assertGreater(w(100), w(1000))


class TestEvidence(unittest.TestCase):
    def ev(self, seq, groups=None):
        newest_first = list(reversed(seq))
        g = None if groups is None else list(reversed(groups))
        return detect_mod.evidence(newest_first, g)

    def test_regression_is_one_flip(self):
        e = self.ev([P] * 10 + [F] * 4)
        self.assertEqual((e["flips"], e["evidence"], e["pattern"]),
                         (1, "weak", "regression"))

    def test_fix_is_one_flip_the_other_way(self):
        e = self.ev([F] * 4 + [P] * 3)
        self.assertEqual((e["flips"], e["pattern"]), (1, "fixed"))

    def test_intermittent_is_likely(self):
        e = self.ev([P, F, P, P, F, P])
        self.assertEqual((e["flips"], e["evidence"], e["pattern"]),
                         (4, "likely", "intermittent"))

    def test_skips_do_not_create_or_hide_flips(self):
        e = self.ev([P, "skipped", P, "skipped", F])
        self.assertEqual(e["flips"], 1)

    def test_same_commit_is_confirmed_even_with_one_flip(self):
        e = self.ev([P, P, P, F, P], groups=["a", "b", "c", "d", "d"])
        self.assertTrue(e["same_commit_flip"])
        self.assertEqual(e["evidence"], "confirmed")
        self.assertEqual(e["pattern"], "intermittent")

    def test_different_commits_do_not_confirm(self):
        e = self.ev([P, F], groups=["a", "b"])
        self.assertFalse(e["same_commit_flip"])

    def test_missing_commit_never_groups(self):
        e = self.ev([P, F], groups=[None, None])
        self.assertFalse(e["same_commit_flip"])

    def test_skip_on_same_commit_is_not_a_pass(self):
        e = self.ev([F, "skipped"], groups=["a", "a"])
        self.assertFalse(e["same_commit_flip"])


class TestAnalyzeEvidence(unittest.TestCase):
    def setUp(self):
        self.conn = db_with({
            "t::regressed": [P] * 8 + [F] * 4,
            "t::flaky": [P, F, P, P, F, P, P, P, F, P, P, P],
            "t::once": [P] * 10 + [F, P],
        })
        self.addCleanup(self.conn.close)

    def ids(self, bucket, **kw):
        a = detect_mod.analyze(self.conn, retire_after=0, **kw)
        return sorted(s["test_id"] for s in a[bucket])

    def test_default_is_unchanged_and_labels_the_regression(self):
        self.assertEqual(self.ids("flaky"),
                         ["t::flaky", "t::once", "t::regressed"])
        a = detect_mod.analyze(self.conn, retire_after=0)
        by = {s["test_id"]: s for s in a["flaky"]}
        self.assertEqual(by["t::regressed"]["pattern"], "regression")
        self.assertEqual(by["t::flaky"]["evidence"], "likely")
        self.assertEqual(a["below_evidence"], [])

    def test_likely_drops_single_flip_tests_into_below_evidence(self):
        # t::once has 2 flips (pass,fail,pass) so it stays flaky
        self.assertEqual(self.ids("flaky", min_evidence="likely"),
                         ["t::flaky", "t::once"])
        self.assertEqual(self.ids("below_evidence", min_evidence="likely"),
                         ["t::regressed"])

    def test_confirmed_needs_same_commit(self):
        self.assertEqual(self.ids("flaky", min_evidence="confirmed"), [])

    def test_same_commit_retry_is_confirmed(self):
        conn = store_mod.connect(":memory:")
        self.addCleanup(conn.close)
        for k in range(6):
            store_mod.record_run(conn, [res("t::x", P)], "c%d" % k,
                                 created_at=100 + k)
        store_mod.record_run(conn, [res("t::x", F)], "c5", created_at=200)
        a = detect_mod.analyze(conn, retire_after=0, min_evidence="confirmed")
        self.assertEqual([s["test_id"] for s in a["flaky"]], ["t::x"])
        self.assertTrue(a["flaky"][0]["same_commit_flip"])

    def test_summarize_agrees_with_analyze(self):
        a = detect_mod.analyze(self.conn, retire_after=0)
        for s in a["flaky"]:
            h = detect_mod.summarize(self.conn, s["test_id"], retire_after=0)
            for k in ("flips", "evidence", "pattern", "rate_low", "rate_high"):
                self.assertEqual(h[k], s[k], (s["test_id"], k))

    def test_regression_names_the_first_failing_commit(self):
        a = detect_mod.analyze(self.conn, retire_after=0)
        by = {s["test_id"]: s for s in a["flaky"]}
        self.assertEqual(by["t::regressed"]["first_failing_commit"], "c8")
        self.assertIsNone(by["t::flaky"]["first_failing_commit"])

    def test_range_contains_the_rate(self):
        for s in detect_mod.analyze(self.conn, retire_after=0)["flaky"]:
            self.assertLessEqual(s["rate_low"], s["flake_rate"])
            self.assertGreaterEqual(s["rate_high"], s["flake_rate"])


class TestSurefireFlaky(unittest.TestCase):
    XML = b"""<testsuite name="s"><testcase classname="a.B" name="m" time="1">
<flakyFailure message="boom" type="E" time="0.5">trace</flakyFailure>
<flakyError message="oops" type="E">trace</flakyError>
</testcase>
<testcase classname="a.B" name="n"><rerunFailure message="x"/>
<failure message="final"/></testcase></testsuite>"""

    def test_flaky_children_become_failures_before_the_pass(self):
        r = junit_mod.parse_bytes(self.XML)
        self.assertEqual([(x["test_id"], x["outcome"]) for x in r],
                         [("a.B::m", "failed"), ("a.B::m", "error"),
                          ("a.B::m", "passed"), ("a.B::n", "failed")])
        self.assertEqual(r[0]["message"], "boom")
        self.assertEqual(r[0]["duration_ms"], 500)

    def test_one_report_is_same_run_confirmed_flaky(self):
        conn = store_mod.connect(":memory:")
        self.addCleanup(conn.close)
        for k in range(5):
            store_mod.record_run(conn, junit_mod.parse_bytes(self.XML),
                                 commit_sha=None, created_at=10 + k)
        a = detect_mod.analyze(conn, retire_after=0, min_evidence="confirmed")
        self.assertIn("a.B::m", [s["test_id"] for s in a["flaky"]])

    def test_plain_pass_is_unchanged(self):
        r = junit_mod.parse_bytes(
            b'<testsuite><testcase classname="c" name="n"/></testsuite>')
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["outcome"], "passed")


class TestCli(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="fbev")
        self.db = os.path.join(self.dir, "e.db")
        conn = store_mod.connect(self.db)
        for k in range(12):
            store_mod.record_run(
                conn, [res("t::reg", P if k < 8 else F),
                       res("t::fl", F if k in (2, 5, 9) else P)],
                commit_sha=f"c{k}", created_at=1000 + k)
        conn.close()

    def test_report_json_has_evidence_and_option_filters(self):
        c, out, _ = cli("--db", self.db, "report", "--format", "json")
        self.assertEqual(c, 0)
        d = json.loads(out)
        self.assertEqual({s["test_id"] for s in d["flaky"]},
                         {"t::reg", "t::fl"})
        c, out, _ = cli("--db", self.db, "report", "--format", "json",
                        "--min-evidence", "likely")
        d = json.loads(out)
        self.assertEqual([s["test_id"] for s in d["flaky"]], ["t::fl"])
        self.assertEqual([s["test_id"] for s in d["below_evidence"]],
                         ["t::reg"])

    def test_markdown_shows_range_evidence_and_section(self):
        c, out, _ = cli("--db", self.db, "report", "--min-evidence", "likely")
        self.assertIn("95% range", out)
        self.assertIn("likely (6 flips)", out)
        self.assertIn("Not enough evidence", out)
        self.assertIn("failing since commit c8", out)

    def test_quarantine_respects_min_evidence(self):
        c, out, _ = cli("--db", self.db, "quarantine", "--format", "json",
                        "--min-evidence", "likely")
        self.assertEqual(json.loads(out)["quarantined"], ["t::fl"])

    def test_history_prints_evidence(self):
        c, out, _ = cli("--db", self.db, "history", "--test", "t::reg")
        self.assertIn("evidence: weak (regression?)", out)

    def test_bad_level_exits_2(self):
        with self.assertRaises(SystemExit) as cm:
            cli("--db", self.db, "report", "--min-evidence", "sure")
        self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
