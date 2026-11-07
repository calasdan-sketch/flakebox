"""SQLite store: runs, per-test results, quarantine set; portable JSON
export/import so history can travel between CI caches and laptops."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    commit_sha TEXT,
    branch TEXT,
    created_at INTEGER,
    report_sha TEXT,
    env TEXT
);
CREATE TABLE IF NOT EXISTS results (
    run_id INTEGER,
    test_id TEXT,
    outcome TEXT,
    duration_ms INTEGER,
    message TEXT
);
CREATE INDEX IF NOT EXISTS idx_results_test ON results(test_id);
CREATE INDEX IF NOT EXISTS idx_results_run ON results(run_id);
CREATE TABLE IF NOT EXISTS quarantine (
    test_id TEXT PRIMARY KEY,
    quarantined_at INTEGER,
    reason TEXT,
    owner TEXT,
    expires_at INTEGER
);
"""

EXPORT_FORMAT = 1

# The outcomes flakebox writes (junit.py). An import with any other outcome
# is refused: nothing could count it, and it would be printed by `history`.
OUTCOMES = ("passed", "failed", "error", "skipped", "passed_on_rerun")
TABLES = ("runs", "results", "quarantine")
# the longest test id flakebox records (junit.py skips longer ones with a
# warning; import refuses them): real parametrised ids are a few hundred
MAX_ID = 4096


class NotFlakeboxDB(Exception):
    """An existing file that is not a flakebox database."""


def check_existing(db_path: str) -> None:
    """Fail closed before a read command touches `db_path`: it must be a
    non-empty SQLite file that already has flakebox's tables. Opened
    read-only, so a foreign database is never given flakebox's schema.
    Raises NotFlakeboxDB (or sqlite3.DatabaseError for a non-SQLite file)."""
    if os.path.isfile(db_path) and os.path.getsize(db_path) == 0:
        raise NotFlakeboxDB("the file is empty")
    if not os.path.isfile(db_path):
        return  # a directory and the like: connect() reports it
    conn = _open_ro(db_path)
    try:
        names = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()
    missing = [t for t in TABLES if t not in names]
    if missing:
        raise NotFlakeboxDB("no flakebox tables in it (missing: "
                            + ", ".join(missing) + ")")


def connect(db_path: str) -> sqlite3.Connection:
    """Open (creating/migrating as needed). A file that is not a SQLite
    database raises sqlite3.DatabaseError - the CLI turns that into a
    clean error exit."""
    if db_path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    _migrate(conn)
    # concurrent writers on stock SQLite: wait instead of immediately
    # raising "database is locked", and use WAL so readers don't block
    # writers (no-op on :memory:, which has no journal file).
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _open_ro(db_path: str, copied: bool = False) -> sqlite3.Connection:
    """A read-only connection. A database in WAL mode needs a -shm file
    next to it, which a read-only folder cannot hold ("attempt to write a
    readonly database"): then a private copy is read instead."""
    from pathlib import Path
    uri = Path(db_path).absolute().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchall()
    except sqlite3.OperationalError as e:
        conn.close()
        if copied or ("readonly" not in str(e)
                      and "unable to open" not in str(e)):
            raise
        return _open_ro(_private_copy(db_path), copied=True)
    return conn


def connect_readonly(db_path: str) -> sqlite3.Connection:
    """Open an existing database without writing to it (a CI artifact on
    a read-only mount, a file owned by another user). Nothing is created,
    migrated or switched to WAL. A database written by an older flakebox
    that still needs its one-time upgrade cannot be read this way."""
    conn = _open_ro(db_path)
    runs = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    quar = {row[1] for row in conn.execute("PRAGMA table_info(quarantine)")}
    if not {"report_sha", "env"} <= runs or not {"owner", "expires_at"} <= quar:
        conn.close()
        raise sqlite3.DatabaseError(
            "it is read-only and was written by an older flakebox, which "
            "needs a one-time upgrade: copy it somewhere writable and run "
            "flakebox there")
    return conn


def _private_copy(db_path: str) -> str:
    """A copy of the database (and its -wal file, if any) in a fresh
    temporary folder that is removed when the program exits."""
    import atexit
    import shutil
    import tempfile
    folder = tempfile.mkdtemp(prefix="flakebox-ro-")
    atexit.register(shutil.rmtree, folder, True)
    copy = os.path.join(folder, "history.db")
    shutil.copyfile(db_path, copy)
    if os.path.isfile(db_path + "-wal"):
        shutil.copyfile(db_path + "-wal", copy + "-wal")
    return copy


def write_text_atomic(path: str, text: str) -> None:
    """Write `text` (UTF-8, LF line ends on every OS) so that a reader
    never sees half a file: a temporary file in the same folder, then
    os.replace. A target that is not a plain file (a pipe, /dev/stdout) is
    written directly. On Windows os.replace fails while another program
    holds the target open; that is an ordinary OSError for the caller."""
    import tempfile
    data = text.encode("utf-8")
    if os.path.lexists(path) and (os.path.islink(path)
                                  or not os.path.isfile(path)):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".flakebox-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            mode = os.stat(path).st_mode & 0o777
        except OSError:
            mode = 0o666 & ~_umask()
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _umask() -> int:
    old = os.umask(0)
    os.umask(old)
    return old


def _migrate(conn: sqlite3.Connection) -> None:
    """DBs recorded by flakebox < 0.3 have no report_sha column; runs
    recorded without a report hash (older flakebox, or the API) get a
    content fingerprint so export/import can recognise them."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    if "report_sha" not in cols:
        conn.execute("ALTER TABLE runs ADD COLUMN report_sha TEXT")
        conn.commit()
    if "env" not in cols:   # flakebox < 0.5: every run had one environment
        conn.execute("ALTER TABLE runs ADD COLUMN env TEXT")
        conn.commit()
    qcols = {row[1] for row in conn.execute("PRAGMA table_info(quarantine)")}
    for col, kind in (("owner", "TEXT"), ("expires_at", "INTEGER")):
        if col not in qcols:    # flakebox < 0.6: a quarantine never expired
            conn.execute(f"ALTER TABLE quarantine ADD COLUMN {col} {kind}")
            conn.commit()
    fingerprint_legacy_runs(conn)


LEGACY_PREFIX = "legacy:"


def legacy_fingerprint(commit_sha, created_at, results) -> str:
    """Stand-in for the report hash of a run recorded without one: a
    digest of commit + timestamp + the results, so the same run exported
    and imported again is recognised. `results` are
    [test_id, outcome, duration_ms, message] rows in recorded order.
    Prefixed so it can never collide with a real report hash."""
    body = json.dumps([commit_sha, created_at,
                       [list(r) for r in results]],
                      sort_keys=True, separators=(",", ":"))
    return LEGACY_PREFIX + hashlib.sha256(body.encode("utf-8")).hexdigest()


def fingerprint_legacy_runs(conn: sqlite3.Connection) -> int:
    """Give every run without a report_sha its fingerprint. Returns how
    many were stamped (normally 0: a quick NULL scan)."""
    rows = conn.execute("SELECT id, commit_sha, created_at FROM runs "
                        "WHERE report_sha IS NULL").fetchall()
    for run_id, commit, at in rows:
        results = conn.execute(
            "SELECT test_id, outcome, duration_ms, message FROM results "
            "WHERE run_id = ? ORDER BY rowid", (run_id,)).fetchall()
        conn.execute("UPDATE runs SET report_sha = ? WHERE id = ?",
                     (legacy_fingerprint(commit, at, results), run_id))
    if rows:
        conn.commit()
    return len(rows)


def find_run(conn: sqlite3.Connection, commit_sha: str | None,
             report_sha: str | None, env: str | None = None) -> int | None:
    """The id of a run already recorded from the same report (same
    commit, same environment, same report bytes), or None."""
    if report_sha is None:
        return None
    row = conn.execute(
        "SELECT id FROM runs WHERE commit_sha IS ? AND report_sha = ? "
        "AND env IS ? ORDER BY id LIMIT 1",
        (commit_sha, report_sha, env)).fetchone()
    return row[0] if row else None


def record_run(conn: sqlite3.Connection, results: list[dict],
               commit_sha: str | None = None,
               branch: str | None = None,
               report_sha: str | None = None,
               created_at: int | None = None,
               env: str | None = None) -> int:
    at = int(time.time()) if created_at is None else int(created_at)
    rows = [(r["test_id"], r["outcome"], r["duration_ms"], r["message"])
            for r in results]
    if report_sha is None:  # no report bytes to hash: fingerprint the content
        report_sha = legacy_fingerprint(commit_sha, at, rows)
    cur = conn.cursor()
    cur.execute("INSERT INTO runs (commit_sha, branch, created_at, report_sha,"
                " env) VALUES (?, ?, ?, ?, ?)",
                (commit_sha, branch, at, report_sha, env))
    run_id = cur.lastrowid
    cur.executemany(
        "INSERT INTO results (run_id, test_id, outcome, duration_ms, message)"
        " VALUES (?, ?, ?, ?, ?)", [(run_id,) + row for row in rows])
    conn.commit()
    return run_id


# Recency. "Newest" means the newest `created_at`, and the row id only
# breaks a tie: `flakebox import` appends rows, so an older export imported
# after newer local runs gets the HIGHER ids, and ordering by id would make
# its old runs look like the latest (a test that ran in every recent run
# reported retired, a recovered one flaky). A run without a timestamp
# (NULL) sorts as the oldest.
NEWEST_FIRST = "runs.created_at DESC, runs.id DESC"


def test_history(conn: sqlite3.Connection, test_id: str,
                 limit: int = 50, scoped: bool = False) -> list[dict]:
    """One test's results, newest run first (see NEWEST_FIRST). `scoped`
    keeps only the runs apply_scope() left in scope (branch, age, and not
    a CI outage)."""
    cur = conn.cursor()
    join = " JOIN scoped_runs sr ON sr.id = runs.id" if scoped else ""
    cur.execute(
        "SELECT r.outcome, r.duration_ms, runs.commit_sha, runs.created_at,"
        " r.message, runs.env, runs.id FROM results r"
        f" JOIN runs ON r.run_id = runs.id{join}"
        f" WHERE r.test_id = ? ORDER BY {NEWEST_FIRST} LIMIT ?",
        (test_id, limit))
    return [{"outcome": o, "duration_ms": d, "commit": c, "at": t,
             "message": m, "env": e, "run_id": rid}
            for o, d, c, t, m, e, rid in cur.fetchall()]


def recent_run_ids(conn: sqlite3.Connection, n: int,
                   scoped: bool = False) -> list[int]:
    """Ids of the newest `n` recorded runs (newest first, see
    NEWEST_FIRST); with `scoped`, of the newest `n` runs in scope."""
    join = " JOIN scoped_runs sr ON sr.id = runs.id" if scoped else ""
    cur = conn.execute(f"SELECT runs.id FROM runs{join} "
                       f"ORDER BY {NEWEST_FIRST} LIMIT ?", (max(int(n), 0),))
    return [row[0] for row in cur.fetchall()]


def active_test_ids(conn: sqlite3.Connection, retire_after: int,
                    scoped: bool = False) -> set[str]:
    """Tests that appeared in at least one of the newest `retire_after`
    runs. Anything else with history is retired: deleted or renamed, and
    must not be reported as failing forever."""
    ids = recent_run_ids(conn, retire_after, scoped)
    if not ids:
        return set()
    marks = ",".join("?" * len(ids))
    cur = conn.execute(
        f"SELECT DISTINCT test_id FROM results WHERE run_id IN ({marks})", ids)
    return {row[0] for row in cur.fetchall()}


def quarantine_add(conn: sqlite3.Connection, test_id: str,
                   reason: str = "", at: int | None = None,
                   owner: str | None = None,
                   expires_at: int | None = None) -> bool:
    """Add a test to the quarantine set. Idempotent (set semantics): an
    already-quarantined test keeps its original timestamp, reason, owner
    and expiry. `expires_at` (epoch seconds) is when the quarantine ends
    and the test runs - and can fail the build - again; None never
    expires. Returns True if the test was newly quarantined."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO quarantine "
        "(test_id, quarantined_at, reason, owner, expires_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (test_id, int(time.time()) if at is None else int(at), reason,
         owner, None if expires_at is None else int(expires_at)))
    conn.commit()
    return cur.rowcount == 1


def quarantine_renew(conn: sqlite3.Connection, test_id: str,
                     expires_at: int | None, owner: str | None = None) -> bool:
    """Set a new expiry (and, if given, owner) on a quarantined test.
    Returns False if the test is not quarantined."""
    if owner is None:
        cur = conn.execute("UPDATE quarantine SET expires_at = ? "
                           "WHERE test_id = ?", (expires_at, test_id))
    else:
        cur = conn.execute("UPDATE quarantine SET expires_at = ?, owner = ? "
                           "WHERE test_id = ?", (expires_at, owner, test_id))
    conn.commit()
    return cur.rowcount == 1


def quarantine_remove(conn: sqlite3.Connection, test_id: str) -> bool:
    """Release a test. Returns True if it was in quarantine."""
    cur = conn.execute("DELETE FROM quarantine WHERE test_id = ?", (test_id,))
    conn.commit()
    return cur.rowcount == 1


def run_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]


def quarantined(conn: sqlite3.Connection) -> list[dict]:
    """Every quarantine entry, expired ones included (see expired())."""
    cur = conn.cursor()
    cur.execute("SELECT test_id, quarantined_at, reason, owner, expires_at "
                "FROM quarantine")
    return [{"test_id": t, "at": a, "reason": r, "owner": o,
             "expires_at": e} for t, a, r, o, e in cur.fetchall()]


def expired(entry: dict, now: float | None = None) -> bool:
    """Has this quarantine entry's expiry passed?"""
    e = entry.get("expires_at")
    return e is not None and e <= (time.time() if now is None else now)


def is_quarantined(conn: sqlite3.Connection, test_id: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT expires_at FROM quarantine WHERE test_id = ?",
                (test_id,))
    row = cur.fetchone()
    return row is not None and not expired({"expires_at": row[0]})


# ---------------------------------------------------------------------------
# scope: which runs count as evidence
# ---------------------------------------------------------------------------

# A run in which at least this share of the executed tests failed, out of at
# least OUTAGE_MIN_TESTS tests, is a CI/infrastructure outage (database down,
# runner out of disk, bad dependency): not evidence about any single test.
# Without this a mass failure plus the re-run that went green makes every
# test of the suite "proven flaky" (same commit, pass and failure).
OUTAGE_SHARE = 0.5
OUTAGE_MIN_TESTS = 20


def outage_runs(conn: sqlite3.Connection, share: float = OUTAGE_SHARE,
                min_tests: int = OUTAGE_MIN_TESTS) -> list[dict]:
    """Runs that look like an outage: [{run_id, commit, failed, executed}],
    oldest first. `share` <= 0 turns the check off."""
    if share <= 0:
        return []
    cur = conn.execute(
        "SELECT r.run_id, runs.commit_sha,"
        "       SUM(CASE WHEN r.outcome IN ('failed','error') THEN 1 ELSE 0 END),"
        "       SUM(CASE WHEN r.outcome != 'skipped' THEN 1 ELSE 0 END)"
        " FROM results r JOIN runs ON runs.id = r.run_id"
        " GROUP BY r.run_id HAVING SUM(CASE WHEN r.outcome != 'skipped'"
        "                                   THEN 1 ELSE 0 END) >= ?"
        " ORDER BY r.run_id", (max(int(min_tests), 1),))
    return [{"run_id": rid, "commit": commit, "failed": failed,
             "executed": executed}
            for rid, commit, failed, executed in cur.fetchall()
            if failed >= share * executed]


def apply_scope(conn: sqlite3.Connection, branch: str | None = None,
                since_days: float | None = None,
                outage_share: float = OUTAGE_SHARE,
                outage_min_tests: int = OUTAGE_MIN_TESTS,
                now: float | None = None) -> dict:
    """Fill the temp table `scoped_runs` with the ids of the runs that
    count: recorded on `branch` (when given), within the last `since_days`
    (when given), and not an outage (see outage_runs()). Returns
    {runs, in_scope, outages: [...]}. Queries that join `scoped_runs` see
    only those runs. Nothing is written to the database file."""
    conn.execute("DROP TABLE IF EXISTS temp.scoped_runs")
    conn.execute("CREATE TEMP TABLE scoped_runs (id INTEGER PRIMARY KEY)")
    where, params = [], []
    if branch is not None:
        where.append("branch = ?")
        params.append(branch)
    if since_days is not None:
        where.append("created_at >= ?")
        params.append((time.time() if now is None else now)
                      - float(since_days) * 86400)
    conn.execute("INSERT INTO scoped_runs SELECT id FROM runs"
                 + (" WHERE " + " AND ".join(where) if where else ""),
                 params)
    outages = outage_runs(conn, outage_share, outage_min_tests)
    if outages:
        ids = [o["run_id"] for o in outages]
        try:   # one statement however many outages there are
            conn.execute("DELETE FROM scoped_runs WHERE id IN "
                         "(SELECT value FROM json_each(?))",
                         (json.dumps(ids),))
        except sqlite3.OperationalError:   # SQLite built without JSON1
            conn.executemany("DELETE FROM scoped_runs WHERE id = ?",
                             [(i,) for i in ids])
    n_in = conn.execute("SELECT COUNT(*) FROM scoped_runs").fetchone()[0]
    return {"runs": run_count(conn), "in_scope": n_in, "outages": outages,
            "branch": branch, "since_days": since_days}


def impact(conn: sqlite3.Connection, window: int, flaky_ids: set) -> dict:
    """What flaky tests cost, over the newest `window` in-scope runs:
    {runs, red_runs, red_only_flaky, alone: {test_id: runs in which it was
    the ONLY failing test}}. A run is red when a test failed or errored in
    it (a pass on retry ended green); `red_only_flaky` counts red runs in
    which every failing test is in `flaky_ids`, i.e. the builds that
    quarantining the flaky set would have turned green."""
    ids = recent_run_ids(conn, window, scoped=True)
    out = {"runs": len(ids), "red_runs": 0, "red_only_flaky": 0, "alone": {},
           "failed_in": {}}
    if not ids:
        return out
    failed: dict[int, set] = {}
    cur = conn.execute(
        "SELECT run_id, test_id FROM results WHERE outcome IN "
        "('failed','error') AND run_id IN (%s)" % ",".join("?" * len(ids)),
        ids)
    for rid, tid in cur.fetchall():
        failed.setdefault(rid, set()).add(tid)
    for tids in failed.values():
        out["red_runs"] += 1
        if tids <= flaky_ids:
            out["red_only_flaky"] += 1
        if len(tids) == 1:
            (t,) = tids
            out["alone"][t] = out["alone"].get(t, 0) + 1
        for t in tids:
            out["failed_in"][t] = out["failed_in"].get(t, 0) + 1
    return out


def prune(conn: sqlite3.Connection, keep_runs: int | None = None,
          older_than_days: float | None = None, dry_run: bool = False,
          now: float | None = None) -> dict:
    """Delete old runs and their results; the quarantine set is never
    touched. The newest `keep_runs` runs are always kept (100 when only
    `older_than_days` is given); with `older_than_days` only runs older than
    that are candidates, otherwise every run beyond the newest `keep_runs`.
    A run without a timestamp counts as the oldest. Returns {runs, results,
    kept}; with `dry_run` nothing is deleted."""
    if keep_runs is None and older_than_days is None:
        raise ValueError("give keep_runs or older_than_days")
    floor = 100 if keep_runs is None else int(keep_runs)
    if floor < 1:
        raise ValueError("keep_runs must be at least 1")
    protected = set(recent_run_ids(conn, floor))
    cutoff = None if older_than_days is None else \
        (time.time() if now is None else now) - float(older_than_days) * 86400
    doomed = []
    for rid, at in conn.execute("SELECT id, created_at FROM runs"):
        if rid in protected:
            continue
        if cutoff is None or at is None or at < cutoff:
            doomed.append(rid)
    n_results = 0
    for i in range(0, len(doomed), 500):
        chunk = doomed[i:i + 500]
        marks = ",".join("?" * len(chunk))
        n_results += conn.execute(
            f"SELECT COUNT(*) FROM results WHERE run_id IN ({marks})",
            chunk).fetchone()[0]
        if not dry_run:
            conn.execute(f"DELETE FROM results WHERE run_id IN ({marks})",
                         chunk)
            conn.execute(f"DELETE FROM runs WHERE id IN ({marks})", chunk)
    if not dry_run:
        conn.commit()
    return {"runs": len(doomed), "results": n_results,
            "kept": run_count(conn) if not dry_run
            else run_count(conn) - len(doomed)}


# ---------------------------------------------------------------------------
# export / import: the whole DB as one JSON document
# ---------------------------------------------------------------------------


def export_data(conn: sqlite3.Connection) -> dict:
    """Everything in the DB as plain JSON (runs with their results, and
    the quarantine set). Written by `flakebox export`; read back by
    `flakebox import`, which merges instead of overwriting."""
    runs = []
    cur = conn.execute("SELECT id, commit_sha, branch, created_at, report_sha,"
                       " env FROM runs ORDER BY id")
    for run_id, commit, branch, at, sha, env in cur.fetchall():
        rows = conn.execute(
            "SELECT test_id, outcome, duration_ms, message FROM results "
            "WHERE run_id = ? ORDER BY rowid", (run_id,)).fetchall()
        runs.append({"commit": commit, "branch": branch, "created_at": at,
                     "report_sha": sha, "env": env,
                     "results": [list(r) for r in rows]})
    return {"flakebox_export": EXPORT_FORMAT, "runs": runs,
            "quarantine": quarantined(conn)}


def export_file(conn: sqlite3.Connection, path: str) -> dict:
    data = export_data(conn)
    write_text_atomic(path, json.dumps(data, indent=1) + "\n")
    return data


_INT64 = 2 ** 63  # SQLite INTEGER: -_INT64 <= n < _INT64


def _text(value, where: str, optional: bool = True) -> None:
    """`value` must be a str (or None, if optional) that UTF-8 can encode:
    JSON allows a lone surrogate, which SQLite cannot store."""
    if value is None and optional:
        return
    if not isinstance(value, str):
        raise ValueError(f"export: {where} has the wrong type "
                         f"({type(value).__name__})")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"export: {where} is not valid text "
                         f"(a lone surrogate)") from None


def _number(value, where: str) -> None:
    """`value` must be None or a finite int / float (never a bool) that an
    SQLite INTEGER can hold once truncated: NaN, Infinity and 1e300 are
    valid JSON to Python's parser and used to fail halfway through."""
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"export: {where} has the wrong type "
                         f"({type(value).__name__})")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"export: {where} must be a finite number")
    if not -_INT64 <= int(value) < _INT64:
        raise ValueError(f"export: {where} is out of range")


def validate_export(data) -> dict:
    """Check every field of an export document before anything is written;
    a malformed file is a ValueError naming the first bad field, never a
    traceback (or a half-finished import) later. Returns the data."""
    if (not isinstance(data, dict)
            or type(data.get("flakebox_export")) is not int
            or data["flakebox_export"] != EXPORT_FORMAT):
        raise ValueError("not a flakebox export "
                         f"(expected \"flakebox_export\": {EXPORT_FORMAT})")
    runs = data.get("runs")
    if runs is None:
        runs = data["runs"] = []
    if not isinstance(runs, list):
        raise ValueError("export: \"runs\" must be a list")
    for i, run in enumerate(runs):
        if not isinstance(run, dict):
            raise ValueError(f"export: runs[{i}] must be an object")
        _text(run.get("commit"), f"runs[{i}].commit")
        _text(run.get("branch"), f"runs[{i}].branch")
        _text(run.get("env"), f"runs[{i}].env")
        _text(run.get("report_sha"), f"runs[{i}].report_sha")
        _number(run.get("created_at"), f"runs[{i}].created_at")
        results = run.get("results")
        if results is None:
            results = run["results"] = []
        if not isinstance(results, list):
            raise ValueError(f"export: runs[{i}].results must be a list")
        for j, row in enumerate(results):
            where = f"runs[{i}].results[{j}]"
            if (not isinstance(row, (list, tuple)) or len(row) != 4
                    or not isinstance(row[0], str) or not isinstance(row[1], str)):
                raise ValueError(f"export: {where} must be "
                                 f"[test_id, outcome, duration_ms, message]")
            _text(row[0], f"{where}[0] (test_id)", optional=False)
            if not row[0].strip() or len(row[0]) > MAX_ID:
                raise ValueError(
                    f"export: {where}[0] (test_id) is empty or longer "
                    f"than {MAX_ID} characters")
            _text(row[1], f"{where}[1] (outcome)", optional=False)
            if row[1] not in OUTCOMES:
                raise ValueError(f"export: {where}[1] (outcome) is not one of "
                                 f"{', '.join(OUTCOMES)}")
            _number(row[2], f"{where}[2] (duration_ms)")
            _text(row[3], f"{where}[3] (message)")
    quarantine = data.get("quarantine")
    if quarantine is None:
        quarantine = data["quarantine"] = []
    if not isinstance(quarantine, list):
        raise ValueError("export: \"quarantine\" must be a list")
    for i, q in enumerate(quarantine):
        if not isinstance(q, dict) or not isinstance(q.get("test_id"), str):
            raise ValueError(f"export: quarantine[{i}] must be an object "
                             f"with a test_id")
        _text(q["test_id"], f"quarantine[{i}].test_id", optional=False)
        _text(q.get("reason"), f"quarantine[{i}].reason")
        _text(q.get("owner"), f"quarantine[{i}].owner")
        _number(q.get("at"), f"quarantine[{i}].at")
        _number(q.get("expires_at"), f"quarantine[{i}].expires_at")
    return data


def import_data(conn: sqlite3.Connection, data: dict) -> dict:
    """Merge an export into this DB. A run is skipped when a run from the
    same report (commit + report_sha) is already here, so importing the
    same file twice, or importing into the DB it came from, adds nothing.
    A run exported without a report_sha (recorded by flakebox < 0.3) is
    recognised by its content fingerprint instead. Every run keeps the
    `created_at` it was exported with - that, not the order of arrival,
    decides which runs are the newest - and a run exported without one is
    imported as the oldest (0). Quarantine entries merge as a set. Returns
    counts."""
    validate_export(data)
    added = skipped = 0
    for run in sorted(data["runs"], key=lambda r: (r.get("created_at") or 0)):
        rows = [tuple(r) for r in run["results"]]
        at = run.get("created_at")
        sha = run.get("report_sha") or legacy_fingerprint(run.get("commit"),
                                                          at, rows)
        if find_run(conn, run.get("commit"), sha, run.get("env")) is not None:
            skipped += 1
            continue
        results = [{"test_id": t, "outcome": o, "duration_ms": d, "message": m}
                   for t, o, d, m in rows]
        record_run(conn, results, run.get("commit"), run.get("branch"),
                   report_sha=sha, created_at=0 if at is None else at,
                   env=run.get("env"))
        added += 1
    q_added = 0
    for q in data["quarantine"]:
        if quarantine_add(conn, q["test_id"], q.get("reason") or "",
                          at=q.get("at"), owner=q.get("owner"),
                          expires_at=q.get("expires_at")):
            q_added += 1
    return {"runs_added": added, "runs_skipped": skipped,
            "quarantine_added": q_added}


def import_file(conn: sqlite3.Connection, path: str) -> dict:
    """Merge the export in `path` into the DB. Raises OSError if the file
    cannot be read, ValueError if it is not a usable export (JSON nested
    deeper than the parser can follow included)."""
    with open(path, encoding="utf-8") as f:
        try:
            data = json.load(f)
        except RecursionError:
            raise ValueError("nested too deeply") from None
    return import_data(conn, data)
