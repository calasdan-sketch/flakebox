"""Flakebox: self-hosted flaky-test triage for small teams.

Ingests JUnit XML, detects flakiness statistically, quarantines the
flakes, and tells you when they're stable enough to come back.

  flakebox record --junit reports/junit.xml --commit="$SHA"
  flakebox report                        # flaky / broken / stable tables
  flakebox quarantine --format pytest -o .   # skip flakes in CI
  flakebox unquarantine --test pkg.Class::test_x
  flakebox export --out history.json     # carry the DB (CI artifact)
  flakebox import history.json           # merge it into the local DB

--db works before or after the subcommand:
  flakebox --db ci.db report  ==  flakebox report --db ci.db
"""

from __future__ import annotations

import argparse
import datetime
import errno
import glob
import hashlib
import json
import os
import sqlite3
import sys
import time

from . import detect as detect_mod
from . import junit as junit_mod
from . import quarantine as quar_mod
from . import safe
from . import stat as stat_mod
from . import triage as triage_mod
from . import store as store_mod
from . import __version__ as VERSION


def default_db() -> str:
    """~/.flakebox/history.db, resolved at call time so HOME/USERPROFILE
    overrides (tests, CI) are honoured."""
    return os.path.join(os.path.expanduser("~"), ".flakebox", "history.db")


def _harden_streams() -> None:
    """Never crash on a console that cannot encode the report's emoji or
    a test id (e.g. cp1252 on Windows): replace instead of raising."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        # Both handlers raise UnicodeEncodeError on a character the code
        # page lacks: "strict" (the default) and "surrogateescape" (what a
        # piped stdout reports on Windows 11 / Python 3.11, with cp1252).
        if reconfigure is None or getattr(stream, "errors", None) not in (
                "strict", "surrogateescape"):
            continue
        try:
            reconfigure(errors="replace")
        except (OSError, ValueError):
            pass


def _db(path: str | None):
    return store_mod.connect(path or default_db())


class _NoDatabase(Exception):
    """A command that reads history was pointed at a file that is not there."""


def _existing_db(path: str | None, readonly: bool = False):
    """Open a DB that must already exist. `report`, `quarantine`,
    `history`, `export` and `unquarantine` used to create an empty one at
    a mistyped --db and answer "No flaky tests detected" - a gate that
    passes because it looked in the wrong place. Now that is an error."""
    path = path or default_db()
    if path != ":memory:":
        if not os.path.exists(path):
            raise _NoDatabase(path)
        try:
            # a zero-byte file or another program's SQLite database would
            # be given flakebox's schema and reported as "no runs"
            store_mod.check_existing(path)
        except store_mod.NotFlakeboxDB as e:
            raise _NotFlakebox(path, str(e)) from None
    if readonly and path != ":memory:" and not os.access(path, os.W_OK):
        # report / history / export / triage only read: a database on a
        # read-only mount (or owned by someone else) is still usable
        return store_mod.connect_readonly(path)
    return store_mod.connect(path)


class _NotFlakebox(Exception):
    """An existing file that a read command will not treat as history."""


def _short(text: str) -> str:
    return text if len(text) <= 30 else text[:27] + "..."


def _share(text: str) -> float:
    """argparse `type` for a share of the tests, 0 to 1."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid number: {_short(text)!r}") from None
    if not 0 <= value <= 1:      # also rejects nan
        raise argparse.ArgumentTypeError(
            f"{_short(text)} is not between 0 and 1")
    return value


def _age_days(text: str) -> float:
    """argparse `type` for a number of days (finite, positive, small
    enough that the cut-off is still a date)."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid number: {_short(text)!r}") from None
    if not 0 < value <= 36500:   # also rejects nan and inf
        raise argparse.ArgumentTypeError(
            f"{_short(text)} is not between 0 and 36500 days")
    return value


def _scope_kw(args) -> dict:
    """The run filters every detection command shares."""
    return {"branch": getattr(args, "branch", None),
            "since_days": getattr(args, "since_days", None),
            "outage_share": getattr(args, "outage_share",
                                    store_mod.OUTAGE_SHARE)}


def _int64(text: str) -> int:
    """argparse `type` for an integer that reaches the database. SQLite
    stores 64 bits; binding a bigger Python int is an OverflowError, which
    used to end in a traceback."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid int value: {_short(text)!r}") from None
    low, high = -store_mod._INT64, store_mod._INT64 - 1
    if not low <= value <= high:
        raise argparse.ArgumentTypeError(
            f"{_short(text)} is out of range (allowed: {low} to {high})")
    return value


def _days(text: str) -> int:
    """argparse `type` for a number of days: 0..36500."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid int value: {_short(text)!r}") from None
    if not 0 <= value <= 36500:
        raise argparse.ArgumentTypeError("must be between 0 and 36500")
    return value


def _utf8(text: str) -> str:
    """argparse `type` for text that is stored in the database. A byte of
    argv that is not UTF-8 reaches Python as a lone surrogate, which SQLite
    cannot store (a UnicodeEncodeError, and a traceback)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise argparse.ArgumentTypeError(
            "must be valid UTF-8 text (it is stored in the database)") from None
    return text


def _lf_only(stream) -> None:
    """Write "\\n" as "\\n" on `stream`. Text-mode stdout turns it into
    "\\r\\n" on Windows, and Git-Bash's `$(...)` strips only the "\\n", so
    the last word of the deselect line kept a carriage return."""
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(newline="\n")
        except (OSError, ValueError):
            pass


def _is_cwd(path: str) -> bool:
    """Is `path` the current directory (however it is spelled)?"""
    try:
        return os.path.samefile(path, os.getcwd())
    except OSError:
        return False


def _expand(paths: list[str]) -> list[str]:
    """`--junit a.xml b.xml`; a pattern that names no file (`reports/*.xml`
    that the shell left alone, as cmd.exe does) is expanded here, sorted."""
    out = []
    for p in paths:
        if not os.path.exists(p) and any(c in p for c in "*?["):
            hits = sorted(glob.glob(p))
            out.extend(hits if hits else [p])
        else:
            out.append(p)
    return out


def cmd_record(args) -> int:
    paths = _expand(args.junit)
    entries, pytest_style, shas = [], False, []
    for path in paths:
        try:
            raw = junit_mod.read(path)
            got, style = junit_mod.raw_entries(raw, path)
        except FileNotFoundError:
            print(f"error: no such file: {safe.text(path)}", file=sys.stderr)
            return 2
        except Exception as e:
            print(f"error: cannot parse {safe.text(path)}: "
                  f"{safe.text(e)}", file=sys.stderr)
            return 2
        entries += got
        pytest_style = pytest_style or style
        shas.append(junit_mod.report_sha256(raw))
    # shards of one run are one run: a test repeated across them was retried
    results = junit_mod.collapse(entries, pytest_style,
                                 args.duplicate_passes_are_reruns)
    sha = shas[0] if len(shas) == 1 else hashlib.sha256(
        "\n".join(sorted(shas)).encode("ascii")).hexdigest()
    shown = paths[0] if len(paths) == 1 else f"{len(paths)} reports"
    if not results and not args.allow_empty:
        # Nearly always a test step that broke. Recorded, a run with no
        # tests makes every test look absent, and three of them in a row
        # retire the whole suite. Exit 0 all the same: a build that really
        # ran no tests (docs only) is not a failure.
        junit_mod._warn(f"{shown} has no test cases, so it was not "
                        f"recorded (a test step that broke looks like this; "
                        f"--allow-empty records it anyway)")
        return 0
    conn = _db(args.db)
    try:
        if not args.force:
            dup = store_mod.find_run(conn, args.commit, sha, args.env)
            if dup is not None:
                print(f"already recorded as run {dup} (same commit and "
                      f"report); nothing added. --force records it again.")
                return 0
        run_id = store_mod.record_run(conn, results, args.commit, args.branch,
                                      report_sha=sha, env=args.env)
    finally:
        conn.close()
    n_fail = sum(1 for r in results if r["outcome"] in ("failed", "error"))
    n_rerun = sum(1 for r in results
                  if r["outcome"] == junit_mod.PASSED_ON_RERUN)
    rerun = (f", {n_rerun} passed only on a retry (flaky)" if n_rerun else "")
    print(f"recorded run {run_id}: {len(results)} tests, "
          f"{n_fail} failed/error{rerun}")
    out = triage_mod.outage_of(results)
    if out:
        print(f"warning: {out['failed']} of {out['executed']} tests failed: "
              f"this looks like a CI outage, so reports leave run {run_id} "
              f"out (flakebox report --outage-share 0 counts it)",
              file=sys.stderr)
    return 0


def _pct(f: float) -> str:
    return f"{f:.0%}"


def _rate(s: dict) -> str:
    """The flake rate with its 95% interval: `25% (5-70%)`."""
    return (f"{_pct(s['flake_rate'])} "
            f"({s['rate_low'] * 100:.0f}-{s['rate_high'] * 100:.0f}%)")


def _evidence(s: dict) -> str:
    """Why a flaky test is certainly flaky, in a few words ("-" when the
    verdict rests on the pass/fail counts alone)."""
    parts = []
    if s.get("same_commit_flips"):
        n = s["same_commit_flips"]
        parts.append(f"same commit x{n}" if n > 1 else "same commit")
    if s.get("same_run_flips"):
        n = s["same_run_flips"]
        parts.append(f"passed on retry x{n}" if n > 1 else "passed on retry")
    return ", ".join(parts) or "-"


def _date(epoch) -> str:
    """UTC date of an epoch time (`-` when unknown)."""
    try:
        return datetime.datetime.fromtimestamp(
            int(epoch), datetime.timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        return "-"


def _regression(s: dict, cell=safe.md_cell) -> str:
    """` - failing in the last 3 runs after 40 passes; last good commit X,
    first bad Y`: the span a bisect has to search."""
    ch = s.get("change") or {}
    runs_since = ch.get("runs_since", 0)
    before = ch.get("runs_before", 0)
    bits = [f"failing in the last {runs_since} run(s) after "
            f"{before} mostly-passing"]
    good, bad = ch.get("last_good_commit"), ch.get("first_bad_commit")
    if good or bad:
        bits.append(f"last good commit {cell(good or '?')}, first "
                    f"bad {cell(bad or '?')}: bisect between them")
    top = _top_failure(s, cell=cell)
    if top != "-":
        bits.append(top)
    q = " (quarantined: consider releasing it)" if s.get("quarantined") else ""
    return " - " + "; ".join(bits) + q


def _bisect_cmd(s: dict) -> str | None:
    """`git bisect start BAD GOOD --` for a regressed test, or None when
    the span is not known or a commit could not be pasted safely. A value
    that starts with `-` would be read by git as an option, so it is
    refused; so is anything shell_arg() will not quote."""
    ch = s.get("change") or {}
    good, bad = ch.get("last_good_commit"), ch.get("first_bad_commit")
    if not good or not bad:
        return None
    quoted = []
    for commit in (bad, good):
        arg = None if commit.startswith("-") else safe.shell_arg(commit)
        if arg is None or "|" in commit or "`" in commit:
            return None
        quoted.append(arg)
    return "git bisect start " + " ".join(quoted) + " --"


def _top_failure(s: dict, width: int = 60, cell=safe.md_cell) -> str:
    modes = s.get("failure_modes") or []
    if not modes:
        return "-"
    msg = modes[0]["message"]
    if len(msg) > width:
        msg = msg[:width - 3] + "..."
    more = f" (+{len(modes) - 1} more)" if len(modes) > 1 else ""
    fam = modes[0].get("family")
    tag = f"[{fam}] " if fam and fam != "unknown" else ""
    return tag + cell(msg) + more


def _unquarantine_cmd(test_id: str, fallback: str) -> str:
    """The command that releases `test_id`, for a markdown code span. When
    the id cannot be pasted safely (shell_arg() refuses it: a Windows
    shell character, a control character), or would be changed by the
    code span (`|`, a backtick), the `fallback` - a command that needs no
    id - is suggested instead."""
    quoted = safe.shell_arg(test_id)
    if quoted is None or "|" in test_id or "`" in test_id:
        return fallback
    return f"flakebox unquarantine --test {quoted}"


def _left_out(scope: dict) -> str:
    """One line naming the runs the verdicts did not use, '' when none."""
    bits = []
    outs = scope.get("outages") or []
    if outs:
        names = ", ".join(
            f"run {o['run_id']} (commit {safe.md_code(o['commit'] or '-')}, "
            f"{o['failed']} of {o['executed']} tests failed)"
            for o in outs[:5])
        more = f" and {len(outs) - 5} more" if len(outs) > 5 else ""
        bits.append(f"{len(outs)} run(s) left out as CI outages: "
                    f"{names}{more}")
    if scope.get("branch") is not None:
        bits.append(f"only runs on branch {safe.text(scope['branch'])}")
    if scope.get("since_days") is not None:
        bits.append(f"only the last {scope['since_days']:g} day(s)")
    return "; ".join(bits)


def _gh_data(value) -> str:
    """Message text for a GitHub Actions workflow command: shown safely,
    then `%`, CR and LF escaped the way the runner reads them back."""
    return (safe.text(value).replace("%", "%25").replace("\r", "%0D")
            .replace("\n", "%0A"))


def _gh_prop(value) -> str:
    return _gh_data(value).replace(":", "%3A").replace(",", "%2C")


def github_annotations(a: dict, expired: list) -> list[str]:
    """One `::warning` / `::error` workflow command per finding, so the
    findings show on the run page of GitHub Actions. Flaky tests are
    warnings; regressions, broken tests and expired quarantines are errors.
    Only data from the report goes in, and every value is escaped."""
    out = []

    def add(level, title, text):
        out.append(f"::{level} title={_gh_prop(title)}::{_gh_data(text)}")

    for s in a["flaky"]:
        proof = "proven" if s["proven"] else "statistical"
        add("warning", "flaky test",
            f"{s['test_id']} fails {s['failures']} of {s['runs']} runs "
            f"({proof}; {_rate(s)}). Top failure: "
            f"{(s.get('failure_modes') or [{'message': '-'}])[0]['message']}")
    for s in a["regressed"]:
        span = _regression(s, cell=safe.text)
        add("error", "regressed test", f"{s['test_id']}{span}")
    for s in a["broken"]:
        add("error", "consistently failing test",
            f"{s['test_id']} failed {s['failures']} times and never passed")
    for e in expired:
        add("error", "quarantine expired",
            f"{e['test_id']} is running again and can fail the build "
            f"(expired {_date(e['expires_at'])})")
    return out


def _nearest_folder(path: str) -> str:
    folder = os.path.dirname(os.path.abspath(path))
    while folder and not os.path.isdir(folder):
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return folder


def doctor_checks(db_path: str) -> list[dict]:
    """Facts about this install and database, each {name, ok, detail}.
    Nothing is created, changed or sent anywhere."""
    import importlib.util
    import platform
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": ok, "detail": detail})

    add("flakebox", True, VERSION)
    add("python", sys.version_info >= (3, 10),
        f"{platform.python_version()} on {platform.system() or '?'}")
    try:
        has_pytest = importlib.util.find_spec("pytest") is not None
    except (ImportError, ValueError):
        has_pytest = False
    add("pytest", True, "found" if has_pytest else
        "not installed here (only needed to run the quarantine plugin)")
    if db_path == ":memory:":
        add("database", True, "in memory")
        return checks
    if not os.path.exists(db_path):
        folder = _nearest_folder(db_path)
        writable = bool(folder) and os.access(folder, os.W_OK)
        add("database", True, f"{safe.text(db_path)} does not exist yet "
            "(flakebox record creates it)")
        add("database folder", writable, f"{safe.text(folder)} is "
            + ("writable" if writable else "NOT writable: record will fail"))
        return checks
    if os.path.isdir(db_path):
        add("database", False, f"{safe.text(db_path)} is a folder, not a "
            "database file (--db wants a file path)")
        return checks
    try:
        store_mod.check_existing(db_path)
        conn = store_mod.connect_readonly(db_path)
    except store_mod.NotFlakeboxDB as e:
        add("database", False, f"{safe.text(db_path)} is not a flakebox "
            f"database ({safe.text(e)})")
        return checks
    except sqlite3.DatabaseError as e:
        if "older flakebox" in str(e) and os.access(db_path, os.W_OK):
            # a normal command upgrades it on first use; doctor changes
            # nothing, so it only says so
            add("database", True, f"{safe.text(db_path)} was written by an "
                "older flakebox; it is upgraded in place the first time a "
                "command opens it (copy it first if you want a backup)")
            return checks
        add("database", False, f"{safe.text(db_path)} cannot be read "
            f"read-only: {safe.text(e)}")
        return checks
    try:
        runs = store_mod.run_count(conn)
        quarantined = len(store_mod.quarantined(conn))
    finally:
        conn.close()
    add("database", True, f"{safe.text(db_path)}: {runs} run(s), "
        f"{quarantined} quarantined test(s)")
    writable = os.access(db_path, os.W_OK)
    add("database writable", writable, "yes" if writable else
        "no: report/history/export/triage work, record/quarantine will not")
    return checks


def cmd_doctor(args) -> int:
    checks = doctor_checks(args.db or default_db())
    if args.format == "json":
        print(json.dumps(checks, indent=2))
    else:
        for c in checks:
            print(f"{'ok  ' if c['ok'] else 'FAIL'} {c['name']}: "
                  f"{c['detail']}")
    return 0 if all(c["ok"] for c in checks) else 1


def cmd_report(args) -> int:
    conn = _existing_db(args.db, readonly=True)
    try:
        a = detect_mod.analyze(conn, args.min_runs, args.stable_runs,
                               retire_after=args.retire_after,
                               use_commits=not args.ignore_commits,
                               model=args.model, **_scope_kw(args))
        n_runs = store_mod.run_count(conn)
        a["quarantine_expired"] = [
            e for e in store_mod.quarantined(conn) if store_mod.expired(e)]
    finally:
        conn.close()
    if args.format == "json":
        print(json.dumps(a, indent=2))
        return 0
    if args.format == "github":
        for line in github_annotations(a, a["quarantine_expired"]):
            print(line)
        return 0
    print(f"\n# Flakebox report ({safe.text(args.db or default_db())})\n")
    if not n_runs:
        print("No runs recorded yet: nothing to analyze "
              "(flakebox record --junit FILE adds one).\n")
        return 0
    note = _left_out(a["scope"])
    if note:
        print(f"Not counted: {note}.\n")
    if a["scope"]["in_scope"] == 0:
        print("No recorded run is in scope, so there is nothing to "
              "analyze (see above; --outage-share 0 counts every run).\n")
        return 0
    if a["flaky"]:
        print("## Flaky (pass AND fail - quarantine candidates)")
        print("| test | flake rate | fails/passes | runs | proof | "
              "top failure |")
        print("|---|---|---|---|---|---|")
        for s in a["flaky"]:
            q = " \U0001f512" if s["quarantined"] else ""
            print(f"| {safe.md_code(s['test_id'])}{q} | "
                  f"{_rate(s)} | "
                  f"{s['failures']}/{s['passes']} | {s['runs']} | "
                  f"{_evidence(s)} | {_top_failure(s)} |")
        print()
        if any(s["proven"] for s in a["flaky"]):
            print("_proof: the test passed in one run and failed in "
                  "another run of the same commit and environment, or "
                  "failed and then passed on the runner's retry in one "
                  "run - flaky whatever the run count._\n")
    else:
        print("No flaky tests detected. \U0001f389\n")
    cost = a["impact"]
    if cost["red_runs"] and a["flaky"]:
        print(f"_Cost, newest {cost['runs']} run(s): {cost['red_runs']} "
              f"ended red; {cost['red_only_flaky']} of those had no failing "
              f"test except ones listed as flaky or quarantined._")
        top = sorted((s for s in a["flaky"] if s["red_alone"]),
                     key=lambda s: (-s["red_alone"], -s["red_runs"],
                                    s["test_id"]))[:5]
        for s in top:
            print(f"- {safe.md_code(s['test_id'])}: failed in "
                  f"{s['red_runs']} red run(s), the only failure in "
                  f"{s['red_alone']}")
        print()
    if a["regressed"]:
        print("## Regressed (was passing, failing since - a break, "
              "not a flake: fix it, don't quarantine)")
        for s in a["regressed"]:
            print(f"- {safe.md_code(s['test_id'])}{_regression(s)}")
            bisect = _bisect_cmd(s)
            if bisect:
                print(f"  run: {safe.md_code(bisect)}")
        print()
    if a["broken"]:
        print("## Consistently failing (broken, not flaky - fix, don't quarantine)")
        for s in a["broken"]:
            top = _top_failure(s)
            why = f"; {top}" if top != "-" else ""
            print(f"- {safe.md_code(s['test_id'])} ({s['failures']} "
                  f"failures, 0 passes{why})")
        print()
    if a["stable"]:
        print("## Stable - ready to un-quarantine")
        for s in a["stable"]:
            need = (f"; {s['stable_needed']} needed at its old failure rate"
                    if s["stable_needed"] > args.stable_runs else "")
            print(f"- {safe.md_code(s['test_id'])} ({s['pass_streak']} "
                  f"consecutive passes{need})")
            hint = _unquarantine_cmd(
                s["test_id"], f"flakebox unquarantine --all-stable "
                f"--stable-runs {args.stable_runs}")
            print(f"  run: {safe.md_code(hint)}")
        print()
    if a["quarantine_expired"]:
        print("## Quarantine expired (these tests run again and can fail "
              "the build - fix them or renew)")
        for e in a["quarantine_expired"]:
            owner = f", owner {safe.md_cell(e['owner'])}" if e["owner"] else ""
            print(f"- {safe.md_code(e['test_id'])} (expired "
                  f"{_date(e['expires_at'])}{owner})")
        print()
    if a["retired"]:
        print(f"## Retired (absent from the last {args.retire_after} runs - "
              f"deleted or renamed, not counted)")
        for s in a["retired"]:
            q = (" - still quarantined, run: "
                 + safe.md_code(_unquarantine_cmd(
                     s["test_id"], f"flakebox unquarantine --all-retired "
                     f"--retire-after {args.retire_after}"))
                 if s["quarantined"] else "")
            print(f"- {safe.md_code(s['test_id'])} (was {s['status']}; last "
                  f"seen run {s['last_run']}, commit "
                  f"{safe.md_cell(s.get('last_commit') or '-')}){q}")
        print()
    return 0


def cmd_quarantine(args) -> int:
    """Quarantine the current flaky set and emit the WHOLE quarantine set
    in the requested format. Idempotent: running it again adds nothing,
    resets nothing, and still prints the full set (so a CI job can run
    it every build). New entries get an owner and an expiry; an entry
    whose expiry has passed is left out of the set (the test runs again)
    and named on stderr."""
    conn = _existing_db(args.db)
    try:
        a = detect_mod.analyze(conn, args.min_runs, args.stable_runs,
                               retire_after=args.retire_after,
                               use_commits=not args.ignore_commits,
                               model=args.model, **_scope_kw(args))
        released = []
        if args.auto_release:
            released = [s["test_id"] for s in a["stable"]
                        if store_mod.quarantine_remove(conn, s["test_id"])]
        expires = (None if args.expires_days == 0
                   else int(time.time()) + args.expires_days * 86400)
        new = [s["test_id"] for s in a["flaky"]
               if store_mod.quarantine_add(conn, s["test_id"],
                                           reason="auto: flaky",
                                           owner=args.owner,
                                           expires_at=expires)]
        entries = store_mod.quarantined(conn)
    finally:
        conn.close()
    active = {e["test_id"]: e for e in entries if not store_mod.expired(e)}
    lapsed = sorted(e["test_id"] for e in entries if store_mod.expired(e))
    full = sorted(active)
    for tid in released:
        print(f"released (stable): {safe.text(tid)}", file=sys.stderr)
    if lapsed:
        print(f"{len(lapsed)} quarantine(s) expired and are NOT in the set "
              f"(those tests run again): "
              + ", ".join(safe.text(t) for t in lapsed[:5])
              + (" ..." if len(lapsed) > 5 else "")
              + " - fix them, or flakebox renew --test ID --days N",
              file=sys.stderr)
    summary = (f"quarantined {len(new)} new test(s); "
               f"{len(full)} in quarantine.")
    if args.format == "pytest":
        out_dir = args.out or "."
        meta = {t: {k: v for k, v in (("owner", e["owner"]),
                                      ("expires_at", e["expires_at"]))
                    if v is not None} for t, e in active.items()}
        try:
            written = quar_mod.write_pytest(out_dir, full, mode=args.mode,
                                            entries=meta)
        except OSError as e:    # -o is a file, no permission, no such drive
            print(f"error: cannot write the pytest plugin to "
                  f"{safe.text(out_dir)}: {e.strerror or e}", file=sys.stderr)
            return 2
        print(summary)
        for w in written:
            print(f"  wrote {safe.text(w)}")
        # `-p` imports the plugin at start-up. `python -m pytest` puts the
        # current directory on sys.path, the bare `pytest` command does not.
        print("run pytest with: python -m pytest -p flakebox_quarantine")
        if not _is_cwd(out_dir):
            print(f"  ({safe.text(out_dir)} is not the current directory: "
                  f"put it on "
                  f"PYTHONPATH first, or python cannot import the plugin)")
    elif args.format == "deselect":
        # stdout is meant for `eval "pytest $(flakebox quarantine --format
        # deselect)"`: only the (shell-quoted) args go there, the summary
        # goes to stderr
        print(summary, file=sys.stderr)
        _lf_only(sys.stdout)    # no CR at the end of what `$(...)` captures
        print(quar_mod.deselect_line(full))
    elif args.format in quar_mod.RUNNER_FORMATS:
        # stdout is the runner's arguments only, like --format deselect
        print(summary, file=sys.stderr)
        line, left_out = quar_mod.runner_line(args.format, full)
        for t in left_out:
            print(f"not expressible for {args.format}, left running: "
                  f"{safe.text(t)}", file=sys.stderr)
        _lf_only(sys.stdout)
        print(line)
    else:
        print(json.dumps({"quarantined": full, "new": new,
                          "expired": lapsed,
                          "entries": {t: {"owner": e["owner"],
                                          "expires_at": e["expires_at"]}
                                      for t, e in sorted(active.items())}},
                         indent=2))
    return 0


def cmd_renew(args) -> int:
    conn = _existing_db(args.db)
    try:
        expires = (None if args.days == 0
                   else int(time.time()) + args.days * 86400)
        ok = store_mod.quarantine_renew(conn, args.test, expires,
                                        owner=args.owner)
    finally:
        conn.close()
    if not ok:
        print(f"{safe.text(args.test)} is not in quarantine; nothing "
              f"changed", file=sys.stderr)
        return 0
    until = "never" if expires is None else _date(expires)
    print(f"renewed {safe.text(args.test)}: expires {until}")
    print("regenerate the pytest plugin: flakebox quarantine --format pytest")
    return 0


def cmd_unquarantine(args) -> int:
    conn = _existing_db(args.db)
    try:
        if args.test is None:   # --all-stable / --all-retired
            a = detect_mod.analyze(conn, args.min_runs, args.stable_runs,
                                   retire_after=args.retire_after,
                                   use_commits=not args.ignore_commits,
                                   model=args.model, **_scope_kw(args))
            group = a["stable"] if args.all_stable else [
                s for s in a["retired"] if s["quarantined"]]
            released = [s["test_id"] for s in group
                        if store_mod.quarantine_remove(conn, s["test_id"])]
        else:
            removed = store_mod.quarantine_remove(conn, args.test)
    finally:
        conn.close()
    if args.test is None:
        which = "stable" if args.all_stable else "retired"
        print(f"un-quarantined {len(released)} {which} test(s)")
        for tid in released:
            print(f"  {safe.text(tid)}")
        if released:
            print("regenerate the pytest plugin: "
                  "flakebox quarantine --format pytest")
        return 0
    if not removed:
        print(f"{safe.text(args.test)} is not in quarantine; nothing "
              f"changed (flakebox quarantine --format json lists the set)",
              file=sys.stderr)
        return 0
    print(f"un-quarantined {safe.text(args.test)}")
    print("regenerate the pytest plugin: flakebox quarantine --format pytest")
    return 0


MARKER = "<!-- flakebox:triage -->"


def _triage_row(f: dict) -> str:
    v = f["verdict"]
    if v == triage_mod.KNOWN:
        bits = [f"flake rate {_rate(f)} over {f['runs']} runs"]
        if f["proven"]:
            bits.append("proven (same commit or retry)")
        if f["tracking_since"] is not None:
            bits.append(f"tracking since {_date(f['tracking_since'])}")
        bits.append(f"owner {safe.md_cell(f['owner'])}" if f["owner"]
                    else "no owner")
        if f["quarantined"]:
            bits.append("quarantined")
        label = "known flake"
    elif v == triage_mod.BROKEN:
        ch = f.get("change") or {}
        bits = [f"already failing: {f['runs']} runs on record"]
        if ch.get("first_bad_commit"):
            bits.append(f"since commit {safe.md_cell(ch['first_bad_commit'])}")
        label = "BROKEN, re-running will not help"
    elif v == triage_mod.WEAK:
        bits = [f"failed before, only {f['runs']} runs on record"]
        label = "not enough history to call it a flake"
    else:
        bits = ["no flaky history" if f["runs"] else "never seen before"]
        label = "NEW failure, probably real"
    if f.get("family") and f["family"] != "unknown" and v == triage_mod.KNOWN:
        bits.append(f"usually {f['family']}")
    return (f"| {safe.md_code(f['test_id'])} | {label} | "
            f"{'; '.join(bits)} |")


def render_triage(t: dict) -> str:
    fails = t["failures"]
    lines = [MARKER]
    if t.get("outage"):
        o = t["outage"]
        lines.append(f"### Flakebox: {o['failed']} of {o['executed']} tests "
                     f"failed - this looks like a CI outage")
        lines.append("\nWhen most of the suite fails at once the cause is "
                     "usually the environment (a service down, a broken "
                     "runner or dependency), not those tests. Flakebox is "
                     "not judging individual failures in this report and "
                     "will not count it as evidence. Fix the environment "
                     "and re-run.")
        return "\n".join(lines) + "\n"
    if not fails:
        lines.append("### Flakebox: no failures in this report")
        if t["retried"]:
            lines.append(f"\n{len(t['retried'])} test(s) passed only on a "
                         f"retry: " + ", ".join(
                             safe.md_code(x) for x in t["retried"][:10]))
        return "\n".join(lines) + "\n"
    known = sum(1 for f in fails if f["verdict"] == triage_mod.KNOWN)
    lines.append(f"### Flakebox: {len(fails)} failed test(s), "
                 f"{known} known flake(s)")
    if t["all_known"]:
        lines.append("\nEvery failure is a known flake. Re-running is "
                     "reasonable; the owners are tracking them.")
    else:
        lines.append(f"\n**{len(fails) - known} failure(s) are not known "
                     f"flakes - look at those first.**")
    lines += ["", "| test | verdict | detail |", "|---|---|---|"]
    lines += [_triage_row(f) for f in fails[:50]]
    if len(fails) > 50:
        lines.append(f"\n... and {len(fails) - 50} more")
    if t["retried"]:
        lines.append(f"\n{len(t['retried'])} more test(s) passed only on a "
                     f"retry.")
    lines.append("\n_From recorded history only; a verdict is a "
                 "probability, not a proof. Source: flakebox._")
    return "\n".join(lines) + "\n"


def cmd_triage(args) -> int:
    paths = _expand(args.junit)
    entries, pytest_style = [], False
    for path in paths:
        try:
            got, style = junit_mod.raw_entries(junit_mod.read(path), path)
        except FileNotFoundError:
            print(f"error: no such file: {safe.text(path)}", file=sys.stderr)
            return 2
        except Exception as e:
            print(f"error: cannot parse {safe.text(path)}: "
                  f"{safe.text(e)}", file=sys.stderr)
            return 2
        entries += got
        pytest_style = pytest_style or style
    results = junit_mod.collapse(entries, pytest_style)
    path = args.db or default_db()
    conn = None
    if path == ":memory:" or os.path.exists(path):
        conn = _existing_db(args.db, readonly=True)   # a foreign file is still an error
    try:
        t = triage_mod.triage(conn, results, min_runs=args.min_runs,
                              retire_after=args.retire_after,
                              stable_runs=args.stable_runs,
                              use_commits=not args.ignore_commits,
                              model=args.model, **_scope_kw(args))
    finally:
        if conn is not None:
            conn.close()
    if args.format == "json":
        print(json.dumps(t, indent=2))
    else:
        sys.stdout.write(render_triage(t))
    # an outage report is red and judged nothing: never a green gate
    if args.exit_code and (t.get("outage")
                           or (t["failures"] and not t["all_known"])):
        return 1
    return 0


def cmd_history(args) -> int:
    conn = _existing_db(args.db, readonly=True)
    try:
        scope = store_mod.apply_scope(conn, branch=args.branch,
                                      since_days=args.since_days,
                                      outage_share=args.outage_share)
        # under --branch / --since-days the list shows only those runs;
        # outage runs stay in it, marked, so nothing seems to vanish
        outage_ids = {o["run_id"] for o in scope["outages"]}
        hist = store_mod.test_history(
            conn, args.test, limit=args.limit,
            scoped=args.branch is not None or args.since_days is not None)
        if not hist:
            print(f"no history for {safe.text(args.test)}")
            return 0
        # the same thresholds as `report`, so the two never disagree on
        # what a test is (a recovered test is "recovered", not "flaky")
        s = detect_mod.summarize(conn, args.test,
                                 retire_after=args.retire_after,
                                 stable_runs=args.stable_runs,
                                 use_commits=not args.ignore_commits,
                                 model=args.model, scope=scope)
    finally:
        conn.close()
    status = s["status"]
    rate = (f", flake rate {_pct(s['flake_rate'])}"
            if status in (detect_mod.FLAKY, detect_mod.RECOVERED) else "")
    if status == detect_mod.RECOVERED:
        status += f" ({s['pass_streak']} consecutive passes)"
    if s["proven"] and s["status"] == detect_mod.FLAKY:
        status += f" (proof: {_evidence(s)})"
    elif s["runs"] < args.min_runs:
        status += (f" (only {s['runs']} executed runs; report needs "
                   f"{args.min_runs})")
    flags = ("".join([" [quarantined]" if s["quarantined"] else "",
                      " [retired: absent from the newest runs]"
                      if s["retired"] else ""]))
    print(f"\n{safe.text(args.test)}: {status} - {s['passes']} passed, "
          f"{s['failures']} failed over {s['runs']} executed runs "
          f"({s['skips']} skipped{rate}){flags}\n")
    left_out = _left_out(scope)
    if left_out:
        print(f"  {left_out}")
    if s["runs"]:
        print(f"  {s['failures']} failure(s) in {s['runs']} runs: the rate "
              f"is {_rate(s)} (95% interval)")
    ch = s.get("change")
    if ch and ch["kind"] == "regression":
        print(f"  REGRESSION, not a flake:{_regression(s)}")
    elif ch and ch["kind"] == "onset":
        print(f"  the failure rate stepped from {_pct(ch['before'])} to "
              f"{_pct(ch['after'])}; first failure after the step at commit "
              f"{safe.text(ch['first_bad_commit'] or '?')}")
    if s["status"] in (detect_mod.PASSING, detect_mod.RECOVERED):
        pass
    if s["status"] == detect_mod.PASSING and s["runs"]:
        print(f"  never failed in {s['runs']} runs: with 95% confidence "
              f"its failure rate is below {s['rate_high']:.0%}")
    if s["flake_rate"] and s["status"] == detect_mod.FLAKY:
        need = stat_mod.runs_to_catch(s["flake_rate"])
        print(f"  at {_pct(s['flake_rate'])} a failure shows up within "
              f"{need} runs 95% of the time")
    if s["failure_modes"]:
        print("  failure modes (numbers shown as N):")
        for m in s["failure_modes"]:
            fam = m.get("family")
            tag = f" [{fam}]" if fam and fam != "unknown" else ""
            print(f"    {m['count']:>3}x {safe.text(m['message'])}{tag}")
        print()
    for h in hist[:20]:
        # the outcome is escaped too: an imported DB is someone else's data
        line = f"  {safe.text(h['outcome']):7} {safe.text(h['commit'] or '-')}"
        if h.get("env"):
            line += f" [{safe.text(h['env'])}]"
        if h["run_id"] in outage_ids:
            line += " [CI outage run, not counted]"
        if h["outcome"] not in ("passed", "skipped") and h.get("message"):
            msg = next((ln.strip() for ln in h["message"][:4096].splitlines()
                        if ln.strip()), "")
            if len(msg) > 80:
                msg = msg[:77] + "..."
            line += f"  {safe.text(msg)}"
        print(line.rstrip())
    return 0


def cmd_prune(args) -> int:
    """Delete old runs so the database stops growing. Never touches the
    quarantine set."""
    if args.keep_runs is None and args.older_than_days is None:
        print("error: give --keep-runs N and/or --older-than-days D",
              file=sys.stderr)
        return 2
    if args.keep_runs is not None and args.keep_runs < 1:
        print("error: --keep-runs must be at least 1", file=sys.stderr)
        return 2
    conn = _existing_db(args.db)
    try:
        r = store_mod.prune(conn, keep_runs=args.keep_runs,
                            older_than_days=args.older_than_days,
                            dry_run=args.dry_run)
        if args.vacuum and not args.dry_run:
            conn.execute("VACUUM")
    finally:
        conn.close()
    verb = "would delete" if args.dry_run else "deleted"
    print(f"{verb} {r['runs']} run(s) and {r['results']} result(s); "
          f"{r['kept']} run(s) kept")
    if args.keep_runs is not None and args.keep_runs < 50:
        print(f"note: {args.keep_runs} is fewer than the 50 runs per test "
              f"that detection looks at", file=sys.stderr)
    return 0


def cmd_export(args) -> int:
    conn = _existing_db(args.db, readonly=True)
    try:
        try:
            data = store_mod.export_file(conn, args.out)
        except OSError as e:    # a directory, no permission, no such folder
            print(f"error: cannot export to {safe.text(args.out)}: "
                  f"{e.strerror or e}", file=sys.stderr)
            return 2
    finally:
        conn.close()
    print(f"exported {len(data['runs'])} run(s), "
          f"{len(data['quarantine'])} quarantine entr"
          f"{'y' if len(data['quarantine']) == 1 else 'ies'} to "
          f"{safe.text(args.out)}")
    return 0


def cmd_import(args) -> int:
    conn = _db(args.db)
    try:
        totals = {"runs_added": 0, "runs_skipped": 0, "quarantine_added": 0}
        for path in args.files:
            try:
                counts = store_mod.import_file(conn, path)
            except FileNotFoundError:
                print(f"error: no such file: {path}", file=sys.stderr)
                return 2
            except OSError as e:    # a directory, no permission, ...
                print(f"error: cannot import {path}: {e.strerror or e}",
                      file=sys.stderr)
                return 2
            except (ValueError, KeyError, TypeError) as e:
                print(f"error: cannot import {path}: {e}", file=sys.stderr)
                return 2
            for k in totals:
                totals[k] += counts[k]
    finally:
        conn.close()
    print(f"imported {totals['runs_added']} run(s), skipped "
          f"{totals['runs_skipped']} already recorded, "
          f"{totals['quarantine_added']} new quarantine entr"
          f"{'y' if totals['quarantine_added'] == 1 else 'ies'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="flakebox", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    p.add_argument("--db", default=None, metavar="PATH",
                   help=f"SQLite DB path (default {default_db()}). "
                        f"Accepted before or after the subcommand.")
    # the same --db on every subcommand (argparse parents); SUPPRESS so a
    # subcommand that does not mention it leaves the top-level value alone
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH",
                        help="SQLite DB path (same as the top-level --db)")
    detect = argparse.ArgumentParser(add_help=False)
    detect.add_argument("--min-runs", type=int, default=5,
                        help="executed runs (skips excluded) before a test "
                             "can be called flaky or failing (default 5)")
    detect.add_argument("--stable-runs", type=int,
                        default=detect_mod.STABLE_RUNS,
                        help="consecutive passes that make a test stable "
                             f"(default {detect_mod.STABLE_RUNS})")
    detect.add_argument("--retire-after", type=_int64,
                        default=detect_mod.RETIRE_AFTER, metavar="N",
                        help="a test absent from the newest N runs is "
                             "retired (deleted/renamed): listed apart, "
                             f"not counted (default {detect_mod.RETIRE_AFTER}; "
                             "0 disables)")
    detect.add_argument("--model", choices=list(detect_mod.MODELS),
                        default="stat",
                        help="stat (default): a failure rate that stepped "
                             "up at one run is a regression, not a flake, "
                             "and a quarantine is released only after the "
                             "passes it takes to see its old failure rate "
                             "again. legacy: flakebox < 0.6 rules (a pass "
                             "and a failure in the window = flaky; ten "
                             "passes = stable)")
    detect.add_argument("--ignore-commits", action="store_true",
                        help="do not treat a pass and a failure at the same "
                             "commit as proof of flakiness (use it for a DB "
                             "of local runs on an uncommitted worktree)")
    detect.add_argument("--branch", type=_utf8, default=None, metavar="NAME",
                        help="only runs recorded with this --branch (runs "
                             "recorded without one are left out): e.g. what "
                             "is flaky on main")
    detect.add_argument("--since-days", type=_age_days, default=None,
                        metavar="N",
                        help="only runs recorded in the last N days")
    detect.add_argument("--outage-share", type=_share,
                        default=store_mod.OUTAGE_SHARE, metavar="SHARE",
                        help="a run in which this share or more of at least "
                             f"{store_mod.OUTAGE_MIN_TESTS} tests failed is "
                             "a CI outage (database down, runner broken): "
                             "left out of every verdict, and named in the "
                             "report. Default "
                             f"{store_mod.OUTAGE_SHARE}; 0 turns it off")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", parents=[common],
                       help="Ingest a JUnit XML report.")
    r.add_argument("--junit", required=True, nargs="+", metavar="FILE",
                   help="one or more JUnit XML reports (or patterns): "
                        "the shards of one run are recorded as ONE run")
    r.add_argument("--duplicate-passes-are-reruns", action="store_true",
                   help="a test that appears twice and passed both times "
                        "was retried (pytest reports always count so; other "
                        "runners may repeat a name legitimately)")
    r.add_argument("--commit", type=_utf8, default=None)
    r.add_argument("--branch", type=_utf8, default=None)
    r.add_argument("--env", type=_utf8, default=None, metavar="NAME",
                   help="the environment this run is from (e.g. "
                        "linux-py3.12). Same-commit proof only compares runs "
                        "of one environment, so a test that passes on Linux "
                        "and fails on Windows at one commit is not called "
                        "flaky for that. Set it on every matrix leg.")
    r.add_argument("--force", action="store_true",
                   help="record even if this exact report (same commit, "
                        "same bytes) was recorded before")
    r.add_argument("--allow-empty", action="store_true",
                   help="record a report that has no test cases. By default "
                        "it is not recorded (a warning on stderr, exit 0): "
                        "it is nearly always a test step that broke, and "
                        "three of them in a row retire every test")

    rp = sub.add_parser("report", parents=[common, detect],
                        help="Flaky / broken / stable / retired tables.")
    rp.add_argument("--format", choices=["markdown", "json", "github"],
                    default="markdown",
                    help="github prints ::warning / ::error lines that "
                         "GitHub Actions shows on the run page")

    dr = sub.add_parser("doctor", parents=[common],
                        help="Check the install and the database (changes "
                             "nothing). Exit 1 if something is wrong.")
    dr.add_argument("--format", choices=["text", "json"], default="text")

    q = sub.add_parser("quarantine", parents=[common, detect],
                       help="Quarantine the flaky set.")
    q.add_argument("--format",
                   choices=["pytest", "json", "deselect",
                            *quar_mod.RUNNER_FORMATS],
                   default="pytest",
                   help="pytest: a plugin that skips them; deselect / jest "
                        "/ go / maven: the runner's own arguments on "
                        "stdout; json: the set")
    q.add_argument("--owner", type=_utf8, default=None, metavar="NAME",
                   help="who answers for the tests quarantined by this "
                        "command (shown in the plugin's summary and in "
                        "PR comments)")
    q.add_argument("--expires-days", type=_days, default=30, metavar="N",
                   help="a new quarantine ends after N days and the test "
                        "runs - and can fail the build - again (default "
                        "30; 0 = never). flakebox renew extends one")
    q.add_argument("--auto-release", action="store_true",
                   help="first release every quarantined test the report "
                        "lists as stable, so CI keeps the set honest "
                        "without a person")
    q.add_argument("-o", "--out", default=".",
                   help="Output dir for --format pytest.")
    q.add_argument("--mode", choices=list(quar_mod.MODES), default="skip",
                   help="pytest plugin behaviour for quarantined tests: "
                        "skip them (default) or run them as non-strict "
                        "xfail so they keep recording results")

    rn = sub.add_parser("renew", parents=[common],
                        help="Extend a quarantine (or change its owner).")
    rn.add_argument("--test", required=True, type=_utf8)
    rn.add_argument("--days", type=_days, default=30,
                    help="new expiry, days from now (0 = never)")
    rn.add_argument("--owner", type=_utf8, default=None, metavar="NAME")

    t = sub.add_parser("triage", parents=[common, detect],
                       help="Is this report's failure a known flake? A "
                            "pull-request comment from the history, run "
                            "BEFORE flakebox record. Never changes the DB.")
    t.add_argument("--junit", required=True, nargs="+", metavar="FILE")
    t.add_argument("--format", choices=["markdown", "json"],
                   default="markdown")
    t.add_argument("--exit-code", action="store_true",
                   help="exit 1 when any failure is NOT a known flake")

    u = sub.add_parser("unquarantine", parents=[common, detect],
                       help="Release a test, or every stable / retired one.")
    which = u.add_mutually_exclusive_group(required=True)
    which.add_argument("--test", type=_utf8, default=None)
    which.add_argument("--all-stable", action="store_true",
                       help="release every quarantined test the report "
                            "lists as stable (same --stable-runs etc.)")
    which.add_argument("--all-retired", action="store_true",
                       help="release every quarantined test the report "
                            "lists as retired (same --retire-after)")

    h = sub.add_parser("history", parents=[common, detect],
                       help="Per-test run history (same thresholds as "
                            "report, so the status word agrees).")
    h.add_argument("--test", required=True, type=_utf8)
    h.add_argument("--limit", type=_int64, default=50)

    pr = sub.add_parser("prune", parents=[common],
                        help="Delete old runs (the quarantine set stays).")
    pr.add_argument("--keep-runs", type=_int64, default=None, metavar="N",
                    help="always keep the newest N runs; without "
                         "--older-than-days, delete every older one "
                         "(with it, N defaults to 100)")
    pr.add_argument("--older-than-days", type=_age_days, default=None,
                    metavar="D",
                    help="delete runs recorded more than D days ago "
                         "(never the newest --keep-runs)")
    pr.add_argument("--dry-run", action="store_true",
                    help="say what would be deleted, delete nothing")
    pr.add_argument("--vacuum", action="store_true",
                    help="then shrink the file (needs free disk space "
                         "about the size of the database)")
    e = sub.add_parser("export", parents=[common],
                       help="Write the whole DB (runs, results, quarantine) "
                            "as one JSON file - a CI artifact that "
                            "`flakebox import` merges locally.")
    e.add_argument("--out", required=True, metavar="FILE")

    i = sub.add_parser("import", parents=[common],
                       help="Merge one or more `flakebox export` files into "
                            "the DB; runs already present (same commit and "
                            "report) are skipped.")
    i.add_argument("files", nargs="+", metavar="FILE")
    return p


# Tests patch this to exercise the Windows branch on any OS.
_WINDOWS = os.name == "nt"


def _pipe_gone(exc: BaseException) -> bool:
    """Did the reader of our stdout go away?

    POSIX raises BrokenPipeError (EPIPE). Windows reports the same thing as
    a plain OSError with errno EINVAL and no file name (reported for Windows
    11 / Python 3.11: errno 22, winerror None), raised by the FLUSH rather
    than by the print, and it fails a second time at interpreter exit
    (status 120) unless fd 1 is pointed at the null device first."""
    if isinstance(exc, BrokenPipeError):
        return True
    if not isinstance(exc, OSError):
        return False
    if exc.errno == errno.EPIPE:
        return True
    return (_WINDOWS and exc.errno == errno.EINVAL
            and getattr(exc, "filename", None) is None)


def _broken_pipe() -> int:
    """stdout's reader went away (`flakebox report | head`): leave
    quietly. stdout is pointed at the null device first so the
    interpreter's exit-time flush cannot raise the same error again."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass
    return 0


def main(argv=None) -> int:
    _harden_streams()
    args = build_parser().parse_args(argv)
    cmds = {"record": cmd_record, "report": cmd_report,
            "quarantine": cmd_quarantine, "unquarantine": cmd_unquarantine,
            "renew": cmd_renew, "triage": cmd_triage,
            "doctor": cmd_doctor,
            "history": cmd_history, "export": cmd_export,
            "prune": cmd_prune,
            "import": cmd_import}
    try:
        rc = cmds[args.cmd](args)
        if sys.stdout is not None:
            sys.stdout.flush()  # a closed pipe surfaces here, not at interpreter exit
        return rc
    except _NotFlakebox as e:
        print(f"error: {safe.text(e.args[0])} is not a flakebox database "
              f"({safe.text(e.args[1])}); check --db", file=sys.stderr)
        return 2
    except _NoDatabase as e:
        print(f"error: no flakebox database at {safe.text(e.args[0])} "
              f"(nothing recorded there: check --db, or run flakebox record "
              f"/ flakebox import first)", file=sys.stderr)
        return 2
    except sqlite3.DatabaseError as e:
        why = str(e)
        if "readonly" in why:
            why = ("the file is read-only, and this command changes it "
                   "(report, history, export and triage only read)")
        print(f"error: cannot use database "
              f"{safe.text(args.db or default_db())}: {safe.text(why)}",
              file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except OSError as e:
        if _pipe_gone(e):
            return _broken_pipe()
        # a read-only home folder, a full disk, a path that is a file:
        # one line, not a traceback
        where = f" ({safe.text(e.filename)})" if e.filename else ""
        print(f"error: {safe.text(e.strerror or e)}{where}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
