"""Mutation sanity check: break the code on purpose, one line at a time,
and confirm the test suite notices.

    python benchmarks/mutants.py            # all mutants, 4 at a time
    python benchmarks/mutants.py --list

Each mutant is applied to a COPY of the source in a temporary folder (the
real files are never touched) and the fast part of the test suite is run
against it. A mutant is "killed" when at least one test fails. A survivor is
either a test gap or an equivalent change (one that cannot alter behaviour);
the list below says which for the survivors found so far.

This is a sanity check, not a coverage claim: a few dozen hand-picked flips
of the conditions that decide verdicts, not an automated mutation tool.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (name, file, old text, new text). `old` must occur exactly once.
MUTANTS = [
    ("change-point threshold far too eager", "flakebox/stat.py",
     "CHANGE_LR = 12.0", "CHANGE_LR = 0.5"),
    ("change-point needs only 1 run before the step", "flakebox/stat.py",
     "MIN_BEFORE = 3", "MIN_BEFORE = 1"),
    ("wilson without the small-sample correction", "flakebox/stat.py",
     "denom = 1 + z2 / n", "denom = 1"),
    ("wilson upper edge not exact at 100%", "flakebox/stat.py",
     "    if failures >= n:\n        high = 1.0\n", "    pass\n"),
    ("runs_to_catch rounds down", "flakebox/stat.py",
     "return math.ceil(math.log(1 - confidence)",
     "return math.floor(math.log(1 - confidence)"),
    ("a retry-pass no longer makes a test flaky", "flakebox/detect.py",
     "if passes and (failures or reruns):", "if passes and failures:"),
    ("recovered one pass too early", "flakebox/detect.py",
     "if stable_runs and pass_streak >= stable_runs:",
     "if stable_runs and pass_streak >= stable_runs - 1:"),
    ("an error is not a failure", "flakebox/detect.py",
     'FAIL_OUTCOMES = ("failed", "error")', 'FAIL_OUTCOMES = ("failed",)'),
    ("a regression needs only a 20% failure rate", "flakebox/detect.py",
     "REGRESSED_AFTER = 0.8", "REGRESSED_AFTER = 0.2"),
    ("a skip counts as an executed run", "flakebox/detect.py",
     "            skips += 1\n            continue\n",
     "            skips += 1\n"),
    ("min_runs is exclusive", "flakebox/detect.py",
     'if s["runs"] < min_runs:', 'if s["runs"] <= min_runs:'),
    ("newest run decided by row id, not time", "flakebox/store.py",
     'NEWEST_FIRST = "runs.created_at DESC, runs.id DESC"',
     'NEWEST_FIRST = "runs.id DESC"'),
    ("table cell does not escape a pipe", "flakebox/safe.py",
     's = text(value).replace("|", "\\\\|")', "s = text(value)"),
    ("the plugin applies an expired quarantine", "flakebox/quarantine.py",
     "        if _expired(qid):\n            _EXPIRED.add(qid)    # the quarantine ended",
     "        if False:\n            _EXPIRED.add(qid)    # the quarantine ended"),
    ("the plugin summary is empty under xdist", "flakebox/quarantine.py",
     '    _from_reports(terminalreporter)\n    if not',
     '    if not'),
    ("bisect accepts an option-looking commit", "flakebox/cli.py",
     'None if commit.startswith("-")', 'None if commit.startswith("+")'),
    ("github percent not escaped", "flakebox/cli.py",
     'return (safe.text(value).replace("%", "%25")',
     "return (safe.text(value)"),
]

TESTS = ["tests/test_round5.py", "tests/test_flakebox.py",
         "tests/test_round3.py", "tests/test_round4.py",
         "tests/test_proof_and_safety.py", "tests/test_expert2.py"]
SKIP = "not go_ and not maven and not Benchmark and not xdist"


def run_one(item):
    name, path, old, new = item
    tmp = tempfile.mkdtemp(prefix="fbmut-")
    try:
        for part in ("flakebox", "tests", "benchmarks"):
            shutil.copytree(os.path.join(ROOT, part), os.path.join(tmp, part),
                            ignore=shutil.ignore_patterns("__pycache__"))
        for f in ("pyproject.toml", "README.md", "CHANGELOG.md", "LICENSE",
                  "MANIFEST.in", "action.yml"):
            if os.path.exists(os.path.join(ROOT, f)):
                shutil.copy(os.path.join(ROOT, f), tmp)
        target = os.path.join(tmp, path)
        with open(target, encoding="utf-8", newline="") as f:
            text = f.read()
        if text.count(old) != 1:
            return name, "BAD MUTANT (old text found %d times)" % text.count(old)
        with open(target, "w", encoding="utf-8", newline="") as f:
            f.write(text.replace(old, new))
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-x", "-q", "-p",
             "no:cacheprovider", "-k", SKIP] + TESTS,
            cwd=tmp, capture_output=True, text=True, timeout=900)
        return name, "killed" if proc.returncode == 1 else (
            "SURVIVED" if proc.returncode == 0 else
            "error rc=%d" % proc.returncode)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--jobs", type=int, default=4)
    args = ap.parse_args(argv)
    if args.list:
        for m in MUTANTS:
            print(m[0])
        return 0
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(run_one, MUTANTS))
    killed = sum(r[1] == "killed" for r in results)
    for name, verdict in results:
        print(f"{verdict:10} {name}")
    print(f"\n{killed} of {len(results)} mutants killed")
    return 0 if killed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
