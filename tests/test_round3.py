"""0.6.0, round 3: CI outages are not evidence, branch / age scope, what
flakes cost, prune, hostile ids, triage that does not overclaim."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import unittest

from flakebox import detect as detect_mod
from flakebox import junit as junit_mod
from flakebox import store as store_mod
from flakebox import triage as triage_mod

from tests.test_flakebox import (  # noqa: F401  (module fixtures)
    mktemp, result, run_cli, setUpModule, tearDownModule)

T0 = 1_700_000_000


def suite(n=100, failing=0, prefix="m::t", outcome="failed"):
    """n tests; the first `failing` of them failed."""
    return [result(f"{prefix}{i}", outcome if i < failing else "passed")
            for i in range(n)]


def fresh(name="r3.db"):
    db = os.path.join(mktemp(), name)
    return db, store_mod.connect(db)


def analyze(conn, **kw):
    return detect_mod.analyze(conn, **kw)


class TestOutage(unittest.TestCase):
    def outage_then_green(self, share=0.9, n=100):
        db, conn = fresh()
        store_mod.record_run(conn, suite(n, int(n * share)),
                             commit_sha="abc", created_at=T0)
        store_mod.record_run(conn, suite(n, 0), commit_sha="abc",
                             created_at=T0 + 60)
        return db, conn

    def test_mass_failure_plus_green_rerun_is_not_proof(self):
        # before: 90 tests "proven flaky, same commit" after a DB outage
        _db, conn = self.outage_then_green()
        a = analyze(conn)
        self.assertEqual(a["flaky"], [])
        self.assertEqual([o["run_id"] for o in a["scope"]["outages"]], [1])
        self.assertEqual(a["scope"]["outages"][0]["failed"], 90)

    def test_switch_off_restores_the_old_verdict(self):
        _db, conn = self.outage_then_green()
        a = analyze(conn, outage_share=0)
        self.assertEqual(len(a["flaky"]), 90)
        self.assertTrue(all(s["proven"] for s in a["flaky"]))

    def test_small_suites_are_never_an_outage(self):
        _db, conn = fresh()
        store_mod.record_run(conn, suite(10, 9), commit_sha="abc",
                             created_at=T0)
        store_mod.record_run(conn, suite(10, 0), commit_sha="abc",
                             created_at=T0 + 60)
        a = analyze(conn)
        self.assertEqual(a["scope"]["outages"], [])
        self.assertEqual(len(a["flaky"]), 9)

    def test_skips_do_not_count_as_executed(self):
        _db, conn = fresh()
        rs = suite(30, 0) + [result(f"s{i}", "skipped") for i in range(300)]
        rs[0]["outcome"] = "failed"
        store_mod.record_run(conn, rs, commit_sha="c", created_at=T0)
        self.assertEqual(store_mod.outage_runs(conn), [])

    def test_a_real_flake_among_many_tests_still_counts(self):
        _db, conn = fresh()
        for i in range(8):
            rs = suite(100, 0)
            if i % 2:
                rs[3]["outcome"] = "failed"
            store_mod.record_run(conn, rs, commit_sha=f"c{i}",
                                 created_at=T0 + i * 60)
        a = analyze(conn)
        self.assertEqual([s["test_id"] for s in a["flaky"]], ["m::t3"])
        self.assertEqual(a["scope"]["outages"], [])

    def test_outage_failures_do_not_make_a_break_or_a_regression(self):
        _db, conn = fresh()
        for i in range(30):
            store_mod.record_run(conn, suite(40, 0), commit_sha=f"c{i}",
                                 created_at=T0 + i * 60)
        for i in range(30, 36):   # six outage runs in a row
            store_mod.record_run(conn, suite(40, 38), commit_sha=f"c{i}",
                                 created_at=T0 + i * 60)
        a = analyze(conn)
        self.assertEqual((a["flaky"], a["regressed"], a["broken"]),
                         ([], [], []))
        self.assertEqual(len(a["scope"]["outages"]), 6)

    def test_report_names_the_runs_left_out(self):
        db, _conn = self.outage_then_green()
        code, out, _err = run_cli("report", "--db", db)
        self.assertEqual(code, 0)
        self.assertIn("1 run(s) left out as CI outages", out)
        self.assertIn("90 of 100 tests failed", out)
        self.assertNotIn("same commit", out)
        code, out, _err = run_cli("report", "--db", db, "--outage-share", "0")
        self.assertIn("same commit", out)

    def test_quarantine_does_not_pick_up_outage_victims(self):
        db, _conn = self.outage_then_green()
        code, out, _err = run_cli("quarantine", "--db", db,
                                  "--format", "json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["quarantined"], [])

    def test_bad_share_is_a_clean_error(self):
        db, _conn = self.outage_then_green()
        for bad in ("2", "-1", "nan", "x"):
            with self.assertRaises(SystemExit) as cm:
                run_cli("report", "--db", db, "--outage-share", bad)
            self.assertEqual(cm.exception.code, 2)

    def test_triage_on_an_outage_report_judges_nothing_and_fails_closed(self):
        db, conn = fresh()
        for i in range(6):
            store_mod.record_run(conn, suite(100, 0), commit_sha=f"c{i}",
                                 created_at=T0 + i * 60)
        conn.close()
        rep = os.path.join(mktemp(), "o.xml")
        cases = "".join(
            f'<testcase classname="m" name="t{i}">'
            + ('<failure message="db down"/>' if i < 90 else "")
            + "</testcase>" for i in range(100))
        with open(rep, "w") as f:
            f.write(f"<testsuite>{cases}</testsuite>")
        code, out, _err = run_cli("triage", "--db", db, "--junit", rep,
                                  "--exit-code")
        self.assertEqual(code, 1)
        self.assertIn("90 of 100 tests failed", out)
        self.assertIn("CI outage", out)
        self.assertNotIn("NEW failure", out)
        code, out, _err = run_cli("triage", "--db", db, "--junit", rep,
                                  "--format", "json")
        self.assertEqual(json.loads(out)["outage"],
                         {"failed": 90, "executed": 100})
        # switched off: judged as before
        code, out, _err = run_cli("triage", "--db", db, "--junit", rep,
                                  "--outage-share", "0")
        self.assertIn("NEW failure", out)

    def test_history_agrees_with_report(self):
        db, _conn = self.outage_then_green()
        code, out, _err = run_cli("history", "--db", db, "--test", "m::t0")
        self.assertEqual(code, 0)
        self.assertIn("m::t0: passing", out)
        self.assertIn("left out as CI outages", out)
        self.assertIn("[CI outage run, not counted]", out)


class TestScope(unittest.TestCase):
    def two_branches(self):
        _db, conn = fresh()
        for i in range(8):   # main: m::t1 flakes; feature: m::t2 flakes
            rs = suite(25, 0)
            if i % 2:
                rs[1]["outcome"] = "failed"
            store_mod.record_run(conn, rs, commit_sha=f"a{i}", branch="main",
                                 created_at=T0 + i * 120)
            rs = suite(25, 0)
            if i % 2:
                rs[2]["outcome"] = "failed"
            store_mod.record_run(conn, rs, commit_sha=f"b{i}",
                                 branch="feature",
                                 created_at=T0 + i * 120 + 60)
        return conn

    def test_branch_scopes_the_verdicts(self):
        conn = self.two_branches()
        both = {s["test_id"] for s in analyze(conn)["flaky"]}
        main = {s["test_id"] for s in analyze(conn, branch="main")["flaky"]}
        feat = {s["test_id"]
                for s in analyze(conn, branch="feature")["flaky"]}
        self.assertEqual(both, {"m::t1", "m::t2"})
        self.assertEqual(main, {"m::t1"})
        self.assertEqual(feat, {"m::t2"})

    def test_a_branch_filter_does_not_retire_tests(self):
        # newest runs are all on `feature`; main's tests are not "absent"
        conn = self.two_branches()
        a = analyze(conn, branch="main")
        self.assertEqual(a["retired"], [])

    def test_runs_without_a_branch_are_left_out_by_a_filter(self):
        _db, conn = fresh()
        store_mod.record_run(conn, suite(3, 1), commit_sha="x", created_at=T0)
        self.assertEqual(analyze(conn, branch="main")["scope"]["in_scope"], 0)
        self.assertEqual(analyze(conn)["scope"]["in_scope"], 1)

    def test_since_days(self):
        _db, conn = fresh()
        now = time.time()
        for i in range(6):   # old runs: fails; new runs: passes
            store_mod.record_run(conn, [result("t::a", "failed")],
                                 commit_sha=f"o{i}",
                                 created_at=now - 40 * 86400 + i)
        for i in range(6):
            store_mod.record_run(conn, [result("t::a", "passed")],
                                 commit_sha=f"n{i}",
                                 created_at=now - 3600 + i)
        self.assertEqual(analyze(conn)["flaky"][0]["test_id"], "t::a")
        a = analyze(conn, since_days=7)
        self.assertEqual(a["flaky"], [])
        self.assertEqual(a["scope"]["in_scope"], 6)

    def test_cli_options_and_errors(self):
        conn = self.two_branches()
        db = conn.execute("PRAGMA database_list").fetchone()[2]
        code, out, _err = run_cli("report", "--db", db, "--branch", "main")
        self.assertEqual(code, 0)
        self.assertIn("m::t1", out)
        self.assertNotIn("m::t2", out)
        self.assertIn("only runs on branch main", out)
        for bad in ("0", "-3", "nan", "inf", "x", "99999999"):
            with self.assertRaises(SystemExit):
                run_cli("report", "--db", db, "--since-days", bad)

    def test_history_respects_branch(self):
        conn = self.two_branches()
        db = conn.execute("PRAGMA database_list").fetchone()[2]
        _c, out, _e = run_cli("history", "--db", db, "--test", "m::t2",
                              "--branch", "main")
        self.assertIn("m::t2: passing", out)
        self.assertNotIn("b7", out)   # a feature-branch commit


class TestImpact(unittest.TestCase):
    def build(self):
        _db, conn = fresh()
        plan = [  # (failing tests)
            ["m::t1"], [], ["m::t1"], ["m::t2"], [], ["m::t1", "m::t2"],
            ["m::real"], [], ["m::t2"], [],
        ]
        for i, failing in enumerate(plan):
            rs = [result(t, "failed" if t in failing else "passed")
                  for t in ("m::t1", "m::t2")]
            if i == 6:   # a test seen once: too little history to be flaky
                rs.append(result("m::real", "failed"))
            store_mod.record_run(conn, rs, commit_sha=f"c{i}",
                                 created_at=T0 + i * 60)
        return conn

    def test_counts(self):
        a = analyze(self.build(), min_runs=5)
        cost = a["impact"]
        self.assertEqual(cost["runs"], 10)
        self.assertEqual(cost["red_runs"], 6)
        # run 7 failed only m::real, which is not flaky
        self.assertEqual(cost["red_only_flaky"], 5)
        by = {s["test_id"]: s for s in a["flaky"]}
        self.assertEqual(by["m::t1"]["red_runs"], 3)
        self.assertEqual(by["m::t1"]["red_alone"], 2)
        self.assertEqual(by["m::t2"]["red_alone"], 2)

    def test_no_failures_no_noise(self):
        _db, conn = fresh()
        for i in range(6):
            store_mod.record_run(conn, suite(5, 0), created_at=T0 + i)
        cost = analyze(conn)["impact"]
        self.assertEqual((cost["red_runs"], cost["red_only_flaky"]), (0, 0))

    def test_report_prints_the_cost(self):
        conn = self.build()
        db = conn.execute("PRAGMA database_list").fetchone()[2]
        _c, out, _e = run_cli("report", "--db", db)
        self.assertIn("6 ended red; 5 of those", out)
        self.assertIn("the only failure in 2", out)


class TestPrune(unittest.TestCase):
    def build(self, n=12):
        db, conn = fresh()
        now = time.time()
        for i in range(n):
            store_mod.record_run(conn, suite(4, 0), commit_sha=f"c{i}",
                                 created_at=now - (n - i) * 86400)
        store_mod.quarantine_add(conn, "m::t0", "auto: flaky")
        return db, conn

    def counts(self, conn):
        return (conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
                conn.execute("SELECT COUNT(*) FROM results").fetchone()[0])

    def test_keep_runs(self):
        db, conn = self.build()
        r = store_mod.prune(conn, keep_runs=5)
        self.assertEqual((r["runs"], r["results"], r["kept"]), (7, 28, 5))
        self.assertEqual(self.counts(conn), (5, 20))
        self.assertEqual(len(store_mod.quarantined(conn)), 1)
        left = [row[0] for row in conn.execute(
            "SELECT commit_sha FROM runs ORDER BY id")]
        self.assertEqual(left, [f"c{i}" for i in range(7, 12)])

    def test_older_than_days_keeps_the_floor(self):
        db, conn = self.build()
        r = store_mod.prune(conn, older_than_days=5, keep_runs=3)
        self.assertEqual(r["runs"], 8)   # c0..c7 are older than 5 days
        self.assertEqual(self.counts(conn)[0], 4)
        # everything left is older than half a day, but the newest 4 stay
        r = store_mod.prune(conn, older_than_days=0.5, keep_runs=4)
        self.assertEqual(r["runs"], 0)
        r = store_mod.prune(conn, older_than_days=0.5, keep_runs=2)
        self.assertEqual(r["runs"], 2)

    def test_dry_run_deletes_nothing(self):
        db, conn = self.build()
        r = store_mod.prune(conn, keep_runs=2, dry_run=True)
        self.assertEqual((r["runs"], r["kept"]), (10, 2))
        self.assertEqual(self.counts(conn)[0], 12)

    def test_needs_an_argument(self):
        _db, conn = self.build()
        with self.assertRaises(ValueError):
            store_mod.prune(conn)
        with self.assertRaises(ValueError):
            store_mod.prune(conn, keep_runs=0)

    def test_cli(self):
        db, conn = self.build()
        conn.close()
        code, out, err = run_cli("prune", "--db", db)
        self.assertEqual(code, 2)
        self.assertIn("--keep-runs", err)
        code, out, err = run_cli("prune", "--db", db, "--keep-runs", "0")
        self.assertEqual(code, 2)
        code, out, err = run_cli("prune", "--db", db, "--keep-runs", "5",
                                 "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would delete 7 run(s) and 28 result(s); 5 run(s) kept",
                      out)
        self.assertIn("fewer than the 50", err)
        code, out, err = run_cli("prune", "--db", db, "--keep-runs", "5",
                                 "--vacuum")
        self.assertIn("deleted 7 run(s)", out)
        conn = store_mod.connect(db)
        self.assertEqual(self.counts(conn), (5, 20))
        conn.close()
        code, out, err = run_cli("report", "--db", db)
        self.assertEqual(code, 0)

    def test_missing_db_is_not_created(self):
        db = os.path.join(mktemp(), "nope.db")
        code, _out, err = run_cli("prune", "--db", db, "--keep-runs", "3")
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(db))


class TestHostileIds(unittest.TestCase):
    def parse(self, body):
        warned = []
        rs = junit_mod.parse_bytes(
            f"<testsuite>{body}</testsuite>".encode(), "x.xml",
            warn=warned.append)
        return rs, warned

    def test_nameless_testcase_is_skipped(self):
        rs, warned = self.parse('<testcase/><testcase classname="" name=" "/>'
                                '<testcase classname="a" name="b"/>')
        self.assertEqual([r["test_id"] for r in rs], ["a::b"])
        self.assertEqual(len(warned), 2)

    def test_huge_id_is_skipped_and_warnings_are_capped(self):
        body = "".join(f'<testcase classname="a" name="{"x" * 5000}{i}"/>'
                        for i in range(50)) + '<testcase name="ok"/>'
        rs, warned = self.parse(body)
        self.assertEqual([r["test_id"] for r in rs], ["ok"])
        self.assertEqual(len(warned), 4)
        self.assertIn("47 more", warned[-1])

    def test_limit_itself_is_allowed(self):
        rs, _w = self.parse(f'<testcase name="{"y" * store_mod.MAX_ID}"/>')
        self.assertEqual(len(rs), 1)

    def test_import_refuses_empty_and_huge_ids(self):
        _db, conn = fresh()
        store_mod.record_run(conn, [result("a::b", "passed")],
                             commit_sha="c", created_at=T0)
        data = store_mod.export_data(conn)
        for bad in ("", "  ", "z" * (store_mod.MAX_ID + 1)):
            data["runs"][0]["results"][0][0] = bad
            path = os.path.join(mktemp(), "e.json")
            with open(path, "w") as f:
                json.dump(data, f)
            code, _out, err = run_cli("import", path, "--db",
                                      os.path.join(mktemp(), "i.db"))
            self.assertEqual(code, 2, bad[:5])
            self.assertIn("test_id", err)

    def test_all_nameless_report_counts_as_empty(self):
        path = os.path.join(mktemp(), "n.xml")
        with open(path, "w") as f:
            f.write("<testsuite><testcase/></testsuite>")
        db = os.path.join(mktemp(), "n.db")
        code, _out, err = run_cli("record", "--junit", path, "--db", db)
        self.assertEqual(code, 0)
        self.assertIn("no test cases", err)


class TestTriageHonesty(unittest.TestCase):
    def test_one_failure_on_record_is_not_broken(self):
        _db, conn = fresh()
        store_mod.record_run(conn, [result("t::new", "failed")],
                             commit_sha="a", created_at=T0)
        store_mod.record_run(conn, [result("t::new", "failed")],
                             commit_sha="b", created_at=T0 + 60)
        out = triage_mod.triage(conn, [dict(result("t::new", "failed"),
                                            message="boom")])
        self.assertEqual(out["failures"][0]["verdict"], triage_mod.WEAK)

    def test_five_failures_is_broken(self):
        _db, conn = fresh()
        for i in range(6):
            store_mod.record_run(conn, [result("t::new", "failed")],
                                 commit_sha=f"c{i}", created_at=T0 + i)
        out = triage_mod.triage(conn, [dict(result("t::new", "failed"),
                                            message="boom")])
        self.assertEqual(out["failures"][0]["verdict"], triage_mod.BROKEN)


class TestDatabaseSurvives(unittest.TestCase):
    def test_scope_table_is_temporary(self):
        db, conn = fresh()
        store_mod.record_run(conn, suite(3, 1), commit_sha="x", created_at=T0)
        analyze(conn)
        conn.close()
        raw = sqlite3.connect(db)
        names = {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master")}
        raw.close()
        self.assertNotIn("scoped_runs", names)

    def test_analyze_twice_on_one_connection(self):
        _db, conn = fresh()
        store_mod.record_run(conn, suite(3, 1), commit_sha="x", created_at=T0)
        self.assertEqual(analyze(conn)["scope"]["in_scope"], 1)
        self.assertEqual(analyze(conn, branch="nope")["scope"]["in_scope"], 0)
        self.assertEqual(analyze(conn)["scope"]["in_scope"], 1)


if __name__ == "__main__":
    unittest.main()


class TestEverythingOutage(unittest.TestCase):
    def test_all_runs_outages_is_said_not_celebrated(self):
        db, conn = fresh()
        for i in range(4):
            store_mod.record_run(conn, suite(30, 29), commit_sha=f"c{i}",
                                 created_at=T0 + i)
        conn.close()
        code, out, _err = run_cli("report", "--db", db)
        self.assertEqual(code, 0)
        self.assertIn("4 run(s) left out as CI outages", out)
        self.assertIn("No recorded run is in scope", out)
        self.assertNotIn("No flaky tests detected", out)


class TestFuzzScopeArguments(unittest.TestCase):
    def test_no_traceback_for_odd_values(self):
        import random
        db, conn = fresh()
        for i in range(8):
            store_mod.record_run(conn, suite(25, 12 + i % 3),
                                 commit_sha=f"c{i}", branch="b\x1b[31m",
                                 created_at=T0 + i)
        conn.close()
        rng = random.Random(7)
        vals = ["0", "1", "0.5", "-1", "nan", "inf", "1e999", "", " ", "x",
                "99999999999999999999", "‮", "a\x00b", "1,5", "٣"]
        for _ in range(120):
            cmd = rng.choice(["report", "history", "quarantine", "triage",
                              "prune", "unquarantine"])
            argv = [cmd, "--db", db]
            if cmd == "history":
                argv += ["--test", "m::t0"]
            if cmd == "triage":
                argv += ["--junit", db]   # not XML: a clean error
            if cmd == "quarantine":
                argv += ["--format", "json"]   # not the plugin files in cwd
            if cmd == "unquarantine":
                argv += ["--all-stable"]
            if cmd == "prune":
                argv += ["--dry-run"]
            for opt in rng.sample(["--branch", "--since-days",
                                   "--outage-share", "--keep-runs",
                                   "--older-than-days"], 2):
                if cmd == "prune" and opt in ("--branch", "--since-days",
                                              "--outage-share"):
                    continue
                if cmd != "prune" and opt in ("--keep-runs",
                                              "--older-than-days"):
                    continue
                argv += [f"{opt}={rng.choice(vals)}"]
            try:
                code, out, err = run_cli(*argv)
            except SystemExit as e:
                self.assertEqual(e.code, 2, argv)
                continue
            except UnicodeEncodeError:
                self.fail(f"traceback for {argv}")
            self.assertIn(code, (0, 1, 2), argv)
            self.assertNotIn("Traceback", err, argv)


class TestReadmeQuickStart(unittest.TestCase):
    """The README's quick start is run, not trusted."""

    def readme(self):
        path = os.path.join(os.path.dirname(__file__), "..", "README.md")
        with open(path, encoding="utf-8") as f:
            return f.read()

    def block(self):
        text = self.readme()
        start = text.index("## Quick start")
        fence = text.index("```bash", start)
        end = text.index("\n```\n", fence)
        return text[fence + len("```bash\n"):end]

    def test_quick_start_runs_as_written(self):
        import shlex
        lines = self.block().splitlines()
        work = mktemp()
        db = os.path.join(work, "qs.db")
        files, cmds, i = {}, [], 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("cat > "):
                name = line.split()[2]
                body = []
                i += 1
                while lines[i] != "EOF":
                    body.append(lines[i])
                    i += 1
                files[name] = "\n".join(body) + "\n"
            elif line.startswith("flakebox "):
                cmds.append(shlex.split(line)[1:])
            i += 1
        self.assertEqual(sorted(files), ["run1.xml", "run2.xml"])
        self.assertEqual([c[0] for c in cmds], ["record", "record", "report"])
        for name, body in files.items():
            with open(os.path.join(work, name), "w") as f:
                f.write(body)
        out = ""
        old = os.getcwd()
        os.chdir(work)
        try:
            for c in cmds:
                code, out, err = run_cli(*c, "--db", db)
                self.assertEqual(code, 0, (c, err))
        finally:
            os.chdir(old)
        text = self.readme()
        sample = text[text.index("```\n## Flaky (pass AND fail - quarantine"):]
        sample = sample[4:sample.index("\n```\n")]
        for line in sample.splitlines():
            self.assertIn(line, out)


class TestRecordWarnsOnOutage(unittest.TestCase):
    def test_warning_on_stderr_and_stdout_unchanged(self):
        path = os.path.join(mktemp(), "o.xml")
        cases = "".join(
            f'<testcase classname="m" name="t{i}">'
            + ('<failure message="x"/>' if i < 20 else "") + "</testcase>"
            for i in range(30))
        with open(path, "w") as f:
            f.write(f"<testsuite>{cases}</testsuite>")
        db = os.path.join(mktemp(), "w.db")
        code, out, err = run_cli("record", "--junit", path, "--db", db)
        self.assertEqual(code, 0)
        self.assertEqual(out, "recorded run 1: 30 tests, 20 failed/error\n")
        self.assertIn("20 of 30 tests failed", err)
        self.assertIn("CI outage", err)
