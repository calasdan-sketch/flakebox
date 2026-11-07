"""Flake detection: statistical, explainable, no ML.

Definitions (skipped runs never count as evidence either way):

- executed runs = passes + failures (``failed`` and ``error`` both fail)
- FLAKY   = at least one pass AND at least one failure across the window,
            over at least ``min_runs`` executed runs, and not currently on
            a pass streak of ``stable_runs``.
- RECOVERED = would be flaky, but the newest ``stable_runs`` executed
            runs all passed: it has recovered and is left alone (not
            re-quarantined); ``report`` and ``history`` both say so.
- FAILING = executed at least ``min_runs`` times and never passed.
            Broken, not flaky - a different problem, don't quarantine it.
- PASSING = executed at least ``min_runs`` times and never failed.
- STABLE  = a quarantined test whose newest ``stable_runs`` executed runs
            all passed - the report tells you to un-quarantine it.
- RETIRED = a test with history that appears in none of the newest
            ``retire_after`` runs: deleted or renamed. Listed on its own
            and otherwise left out, so a test removed from the suite
            does not stay "consistently failing" for fifty more builds.

"Newest" is by the run's ``created_at`` (the row id only breaks a tie), so
importing an older export after newer local runs changes no verdict.

classify() is the one place these words are decided; report, history
and the JSON output all go through it.
"""

from __future__ import annotations

import math

from . import store as store_mod

FLAKY, FAILING, PASSING, UNKNOWN = "flaky", "failing", "passing", "unknown"
RECOVERED = "recovered"
FAIL_OUTCOMES = ("failed", "error")
RETIRE_AFTER = 3  # absent from this many newest runs -> retired
STABLE_RUNS = 10  # consecutive newest passes that make a test stable


def classify(passes: int, failures: int, pass_streak: int = 0,
             stable_runs: int = 0) -> str:
    """The status word for a test's executed runs (no min-runs
    threshold). With `stable_runs` > 0, a pass-and-fail history whose
    newest `stable_runs` executed runs all passed is RECOVERED rather
    than FLAKY - the same call `report` makes, so `history` agrees."""
    if passes and failures:
        if stable_runs and pass_streak >= stable_runs:
            return RECOVERED
        return FLAKY
    if failures:
        return FAILING
    if passes:
        return PASSING
    return UNKNOWN


def stats(outcomes_newest_first: list[str], stable_runs: int = 0) -> dict:
    """Pass/fail/skip counts, fail rate over executed runs, the current
    pass streak (consecutive newest passes; a skip neither extends nor
    breaks it) and the status from classify()."""
    passes = sum(1 for o in outcomes_newest_first if o == "passed")
    fails = sum(1 for o in outcomes_newest_first if o in FAIL_OUTCOMES)
    skips = sum(1 for o in outcomes_newest_first if o == "skipped")
    streak = 0
    for o in outcomes_newest_first:
        if o == "passed":
            streak += 1
        elif o == "skipped":
            continue
        else:
            break
    executed = passes + fails
    return {
        "runs": executed,          # executed runs (skips excluded)
        "recorded": len(outcomes_newest_first),
        "passes": passes,
        "failures": fails,
        "skips": skips,
        "flake_rate": (fails / executed) if executed else 0.0,
        "pass_streak": streak,
        "status": classify(passes, fails, streak, stable_runs),
    }


def wilson(failures: int, executed: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for the true failure rate. A test that
    failed 1 of 5 runs is not "20% flaky": the interval is wide (about
    4%-62%), and `report` shows it so a small sample is not over-read."""
    if executed <= 0:
        return (0.0, 0.0)
    p = failures / executed
    d = 1 + z * z / executed
    centre = (p + z * z / (2 * executed)) / d
    half = (z * math.sqrt(p * (1 - p) / executed
                          + z * z / (4 * executed * executed))) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


# evidence ladder, weakest to strongest
WEAK, LIKELY, CONFIRMED = "weak", "likely", "confirmed"
EVIDENCE_LEVELS = (WEAK, LIKELY, CONFIRMED)


def evidence(outcomes_newest_first: list[str], groups_newest_first=None) -> dict:
    """WHY a pass-and-fail test is called flaky, beyond "it did both".

    - `flips`: pass<->fail transitions over the executed runs (skips are
      ignored). pass,pass,pass,fail,fail,fail has ONE flip: that is a
      regression, not a flake. A flaky test flips back and forth.
    - `same_commit_flip`: a pass AND a failure under one group (the same
      commit, or the same recorded run - what pytest-rerunfailures and
      Maven surefire reruns look like). The code did not change between
      them, so it is the strongest proof there is.
    - `evidence`: confirmed (same-commit flip) > likely (2+ flips) > weak
      (one flip: indistinguishable from a regression or a fix).
    - `pattern`: regression / fixed (one flip, newest outcome fails /
      passes) or intermittent.

    `groups_newest_first[i]` is the commit (or run) key of outcomes[i];
    None entries never group."""
    seq = [o for o in reversed(outcomes_newest_first) if o != "skipped"]
    kinds = ["p" if o == "passed" else "f" for o in seq]
    flips = sum(1 for a, b in zip(kinds, kinds[1:]) if a != b)
    seen: dict = {}
    same = False
    if groups_newest_first is not None:
        for o, g in zip(outcomes_newest_first, groups_newest_first):
            if g is None or o == "skipped":
                continue
            seen.setdefault(g, set()).add("p" if o == "passed" else "f")
        same = any(len(v) == 2 for v in seen.values())
    if same:
        level = CONFIRMED
    elif flips >= 2:
        level = LIKELY
    else:
        level = WEAK
    if flips == 1 and not same:
        pattern = "regression" if kinds[-1] == "f" else "fixed"
    else:
        pattern = "intermittent"
    return {"flips": flips, "same_commit_flip": same, "evidence": level,
            "pattern": pattern}


def meets(level: str, minimum: str) -> bool:
    return EVIDENCE_LEVELS.index(level) >= EVIDENCE_LEVELS.index(minimum)


def _decorate(s: dict, outcomes: list[str], groups) -> None:
    lo, hi = wilson(s["failures"], s["runs"])
    s["rate_low"], s["rate_high"] = round(lo, 4), round(hi, 4)
    s.update(evidence(outcomes, groups))
    s["first_failing_commit"] = None
    if s["pattern"] == "regression" and groups is not None:
        # outcomes are newest first: the oldest failure of the trailing
        # fail streak is where it started breaking (skips don't count)
        first = None
        for o, g in zip(outcomes, groups):
            if o == "skipped":
                continue
            if o == "passed":
                break
            first = g
        if isinstance(first, str):
            s["first_failing_commit"] = first


def summarize(conn, test_id: str, window: int = 50,
              retire_after: int = RETIRE_AFTER,
              stable_runs: int = STABLE_RUNS) -> dict:
    """One test's stats with the same status word `report` would use
    (`flakebox history`)."""
    hist = store_mod.test_history(conn, test_id, limit=window)  # newest first
    s = stats([h["outcome"] for h in hist], stable_runs)
    _decorate(s, [h["outcome"] for h in hist],
              [h["commit"] or ("run", h["run"]) for h in hist])
    s["test_id"] = test_id
    s["quarantined"] = store_mod.is_quarantined(conn, test_id)
    # retire_after 0 disables retirement, as it does for analyze(): with no
    # recent runs to look in, every test would otherwise be "absent"
    s["retired"] = (retire_after > 0 and bool(hist)
                    and test_id not in store_mod.active_test_ids(
                        conn, retire_after))
    return s


def analyze(conn, min_runs: int = 5, stable_runs: int = STABLE_RUNS,
            window: int = 50, retire_after: int = RETIRE_AFTER,
            min_evidence: str = WEAK) -> dict:
    """Return {flaky: [...], broken: [...], stable: [...], retired: [...]}
    ranked lists.

    Single batched query (the most recent `window` runs per test, via
    ROW_NUMBER over (created_at, id) - see store.NEWEST_FIRST), then the
    counts from stats() in Python - no per-test N+1 history fetches.
    Iteration order is first appearance in the results table, which is the
    order of the unsorted `stable` list. Tests absent from the newest
    `retire_after` runs go to `retired` (with where they were last seen)
    and nowhere else.
    """
    cur = conn.cursor()
    cur.execute(
        "SELECT test_id, outcome, run_id, created_at, first_seen, commit_sha FROM ("
        "  SELECT r.test_id AS test_id, r.outcome AS outcome,"
        "         r.run_id AS run_id, runs.created_at AS created_at,"
        "         runs.commit_sha AS commit_sha,"
        "         ROW_NUMBER() OVER (PARTITION BY r.test_id"
        f"                            ORDER BY {store_mod.NEWEST_FIRST}"
        "                           ) AS rn,"
        "         MIN(r.rowid) OVER (PARTITION BY r.test_id) AS first_seen"
        "  FROM results r JOIN runs ON r.run_id = runs.id"
        ") WHERE rn <= ? ORDER BY test_id, rn",
        (window,))
    # outcomes per test, newest-run first (rn 1..window); the first row of
    # a test is its newest run
    by_test: dict[str, tuple[list[str], int, int, int | None]] = {}
    groups: dict[str, list] = {}
    for test_id, outcome, run_id, at, first_seen, sha in cur.fetchall():
        groups.setdefault(test_id, []).append(sha or ("run", run_id))
        if test_id in by_test:
            by_test[test_id][0].append(outcome)
        else:
            by_test[test_id] = ([outcome], first_seen, run_id, at)
    qcur = conn.cursor()
    qcur.execute("SELECT test_id FROM quarantine")
    quarantined_ids = {row[0] for row in qcur.fetchall()}
    recent = set(store_mod.recent_run_ids(conn, retire_after))
    flaky, broken, stable, retired, weak = [], [], [], [], []
    last_seen_at: dict[str, int | None] = {}
    for test_id, (outcomes, _first_seen, last_run, last_at) in sorted(
            by_test.items(), key=lambda kv: kv[1][1]):
        s = stats(outcomes, stable_runs)
        s["test_id"] = test_id
        _decorate(s, outcomes, groups[test_id])
        s["quarantined"] = test_id in quarantined_ids
        if recent and last_run not in recent:  # none of its runs is recent
            s["retired"] = True
            s["last_run"] = last_run
            last_seen_at[test_id] = last_at
            retired.append(s)
            continue
        s["retired"] = False
        if s["runs"] < min_runs:
            continue  # not enough executed runs to say anything
        if s["status"] == FLAKY:  # classify() already set RECOVERED aside
            if meets(s["evidence"], min_evidence):
                flaky.append(s)
            else:  # below the evidence bar: a regression/fix, not a flake
                weak.append(s)
        elif s["status"] == FAILING:
            broken.append(s)
        if s["quarantined"] and s["pass_streak"] >= stable_runs:
            stable.append(s)
    flaky.sort(key=lambda s: (-s["flake_rate"], -s["failures"]))
    broken.sort(key=lambda s: -s["failures"])
    never = float("-inf")  # a run without a timestamp is the oldest
    retired.sort(key=lambda s: (
        -(never if last_seen_at[s["test_id"]] is None
          else last_seen_at[s["test_id"]]), -s["last_run"], s["test_id"]))
    if retired:
        commits = dict(conn.execute(
            "SELECT id, commit_sha FROM runs WHERE id IN (%s)"
            % ",".join("?" * len(retired)),
            [s["last_run"] for s in retired]).fetchall())
        for s in retired:
            s["last_commit"] = commits.get(s["last_run"])
    return {"flaky": flaky, "broken": broken, "stable": stable,
            "retired": retired, "below_evidence": weak}
