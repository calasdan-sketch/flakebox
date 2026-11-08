# Changelog

## 0.6.0 (unreleased)

Benchmark: `python benchmarks/accuracy.py --check` (see README).

### Round 5 (still 0.6.0): the checks earlier rounds had not used

Fixed
- **The "quarantine is never silent" list was empty under pytest-xdist.**
  Workers mark the tests; the process that prints the summary marked
  nothing, so `-n 2` runs skipped quarantined tests with no mention. The
  list (and the "EXPIRED quarantine" lines) are now rebuilt from the
  finished reports. Regenerate the plugin (`flakebox quarantine --format
  pytest`) to get the fix: it is a generated file.
- A missing or damaged `flakebox_quarantine.json` was a Python traceback
  from inside pytest (or, with `"tests": [1]`, an `AttributeError`). It is
  now one `ERROR: flakebox: cannot read the quarantine file ...` line.
- The Wilson interval of a 0% or 100% failure rate was 1e-16 inside its own
  edge (`0.9999999999999999`); the edges are exact now.
- A failure signature cut at 160 characters could end in a space.

Added
- `flakebox doctor`: version, Python, whether pytest is importable, whether
  the database exists, is a flakebox database, is writable; how many runs
  and quarantined tests it holds. Changes nothing; exit 1 if something is
  wrong; `--format json`.
- `report --format github`: one `::warning` (flaky) or `::error`
  (regressed, broken, expired quarantine) line per finding, escaped. Built
  from GitHub's documented escaping rules; not run on a real runner here.
- A regressed test now also prints `git bisect start BAD GOOD --`. Refused
  (no line) for a commit that git would read as an option or that cannot be
  quoted safely.
- `flakebox.__author__`; a test pins the author line ("Calas Automations
  Inc.") in `pyproject.toml`, `LICENSE` and the package.
- `benchmarks/mutants.py`: 17 deliberate breakages of the code that decides
  verdicts; the suite must fail for each (17 of 17 after this round; the
  first run found one gap, now covered).
- Tests: property tests (Wilson against the score-test definition,
  change-point symmetry, skipped runs are never evidence, insertion order
  does not change a report, export then import reproduces it), an upgrade
  test from a database and an export written by 0.4.5 (the real 0.4.5
  wheel was also run by hand), and golden files in `tests/golden/` for the
  markdown, JSON and GitHub reports, history, triage, export, the
  quarantine JSON and the deselect line.

Changed
- Competitor table: the "owner and expiry" row re-read on 2026-11-08
  (Trunk monitor mutes expire; Datadog takes owners from CODEOWNERS).
- A byte-order mark was removed from the first line of `cli.py`.

### Round 4 (still 0.6.0): the first hour of someone who installs it

Fixed
- **A read-only or unusable home folder was a traceback.** Any operating-
  system error that was not a closed pipe (a home that is a file, a full
  disk, a permission error) ended in a Python traceback. It is now one
  `error:` line and exit 2; Ctrl-C is exit 130 with no traceback.
- **`report`, `history`, `export` and `triage` failed on a database you
  cannot write to** ("attempt to write a readonly database"), though they
  only read. They now open it read-only (a WAL database in a read-only
  folder is read from a temporary copy). A command that changes history
  says the file is read-only.
- **The source distribution could not pass its own tests**: `benchmarks/`
  and `CHANGELOG.md` were missing from it (the CI "run the tests from the
  sdist" step would have failed). `MANIFEST.in` now ships them.
- A half-written `flakebox_quarantine.json` / export file could be read by
  the next CI step; both are now written to a temporary file and moved into
  place, with LF line ends on every OS.

Added
- `--junit -` reads the report from standard input (`record`, `triage`).
- A report over 512 MB is refused with one line instead of being read
  into memory.
- `flakebox.__version__` (one place for the version; `cli.VERSION` is the
  same value).
- Package metadata: author, Changelog URL, "Beta" and "Framework :: Pytest"
  classifiers.
- `docs/ROUND4.md` (panel findings, 26 scored ideas, what was not tested)
  and `PUBLISH-CHECKLIST.md`.

Changed
- Behaviour: an unexpected `OSError` used to propagate (two tests asserted
  that); it is now exit 2 with a message.
- README: honest about which version PyPI has (0.4.5; 0.6.0 is unpublished),
  the Windows status (not run), speed numbers, and no `py.typed`.
- Datadog's cell in the comparison now says it tags tests with code owners
  (page re-read 2026-11-07).

### Round 3 (still 0.6.0)

Fixed
- **A CI outage made the whole suite "proven flaky".** A run in which half
  or more of at least 20 tests failed, followed by a green re-run of the
  same commit, gave every failed test a pass and a failure at one commit.
  Such runs are now left out of every verdict (`report`, `quarantine`,
  `unquarantine --all-*`, `history`, `triage`), named in the report, and
  flagged by `record` on stderr. `--outage-share SHARE` moves the line,
  `0` restores the old behaviour. Benchmark: healthy tests called flaky
  after 3 outages 99% -> 0%.
- `triage` of a report that is itself an outage judges nothing and, with
  `--exit-code`, exits 1.
- `triage` called a test that had failed once or twice and never passed
  "BROKEN, re-running will not help"; it is now "not enough history".
- A `<testcase>` with no name, or an id over 4096 characters, was recorded
  (a 5 MB id went into the database and every report). Skipped with a
  warning (at most three, then a count); `import` refuses them.
- `report` said "No flaky tests detected" when every run in the database
  was an outage; it now says no run is in scope.
- The README quick start named `run1.xml` / `run2.xml` without giving them,
  showed a table without the 95% interval, and was never run. It now
  creates the files, and a test executes it and compares the output.

Added
- `--branch NAME`, `--since-days N` on `report`, `quarantine`, `history`,
  `triage`, `unquarantine`; `--outage-share` on the same.
- `report` cost line and JSON `impact` (`runs`, `red_runs`,
  `red_only_flaky`, `alone`); per flaky test `red_runs`, `red_alone`.
  JSON `scope` lists the runs left out.
- `flakebox prune --keep-runs N | --older-than-days D [--dry-run]
  [--vacuum]`.
- Benchmark section "CI outages", with two committed floors.

Changed
- `detect.analyze()` returns two more keys (`scope`, `impact`).
- `store.test_history(..., scoped=False)`, `store.recent_run_ids(...,
  scoped=False)` and `store.active_test_ids(..., scoped=False)` take an
  optional scope flag; defaults unchanged.
- `triage` of a report where most tests failed (e.g. a report of 2,000
  failures and nothing else) now prints the outage notice instead of a
  table.

### Added
- `flakebox triage`, `renew`; `quarantine --owner --expires-days
  --auto-release`; `quarantine --format jest|go|maven`; `record --junit`
  takes several files or patterns; `--model stat|legacy`.
- Status `regressed` (change-point scan), 95% Wilson intervals,
  `stable_needed`, failure-mode `family`; JSON gains `regressed`,
  `rate_low/high`, `change`, `quarantine_expired`.
- Quarantine table: `owner`, `expires_at` (migrated; old entries never
  expire). Export/import carry them. The pytest plugin prints a summary
  of everything it quarantined and ignores an expired entry.
- Action inputs `triage`, `triage-output`.

### Changed
- Default model is `stat`: a regression is no longer listed as flaky or
  auto-quarantined (`--model legacy` for 0.5 behaviour); a quarantined test
  is "stable" after more than `--stable-runs` passes when its old failure
  rate needs more.
- A test repeated inside a report is one retried run: pytest reports (bare
  earlier attempts), fail-then-pass anywhere. Before, an always-failing
  test under `--reruns` read as flaky and a retried green test read as a
  clean pass. `--duplicate-passes-are-reruns` for other runners.
- `quarantine --format json` adds `expired` and `entries`; new quarantines
  expire after 30 days unless `--expires-days 0`.

## 0.5.0 (unreleased)

### Added
- **Proof of flakiness.** A test that passed and failed at the same
  `--commit`, or that Maven Surefire/Failsafe reports as failing and then
  passing on a retry (`<flakyFailure>` / `<flakyError>`, recorded as the new
  outcome `passed_on_rerun`), is flaky with fewer than `--min-runs` runs and
  ranks first. The report has a `proof` column; JSON gains
  `same_commit_flips`, `same_run_flips` and `proven`; `history` names the
  proof. `--ignore-commits` (report, quarantine, history) turns the
  same-commit proof off.
- **Failure modes.** Failure messages are folded into signatures (numbers,
  durations, ports, `0x` addresses become `N`). The report shows each
  flaky/failing test's top failure, `history` the top three with counts and
  each failed run's message, JSON has `failure_modes`. A failure element
  with no `message` attribute now records the first line of its text.
- `record` says how many tests passed only on a retry.

### Changed
- `report`, `quarantine`, `history`, `export` and `unquarantine` refuse a
  `--db` that does not exist (`error: no flakebox database at ...`, exit 2)
  instead of creating an empty one and reporting "No flaky tests detected".
  `record` and `import` still create it. An empty DB reports `No runs
  recorded yet`.
- Every text output escapes control, bidi and zero-width characters from
  test ids, messages, commits and paths. Markdown cells escape `|` and use
  a longer backtick fence when the id contains backticks.
- The suggested `flakebox unquarantine --test ...` command is shell-quoted
  (`--test t::x` instead of `--test "t::x"`), so an id containing `$(...)`
  or `"` cannot run anything when pasted.
- `unquarantine` of a test that is not quarantined says so on stderr
  (still exit 0).
- `store.test_history()` rows include `message`; `store.quarantine_remove()`
  returns whether the test was quarantined.

### Fixed after the panel review (still 0.5.0)
- **Windows unquarantine hints could run commands when pasted** (an id
  like `t::test[a&calc]` or `t::test[%PATH%]` was printed bare by
  `subprocess.list2cmdline`). On Windows an id is now only put in the
  command, double-quoted, when it is made of letters, digits, spaces and
  `_ . : / [ ] - , = + @ # ~`; otherwise the report suggests the new
  `flakebox unquarantine --all-stable` / `--all-retired`, which need no id.
  The same fallback is used on every platform for ids with `|`, a backtick
  or a control character (the escaped form matched nothing).
- `history` escapes the stored outcome; `import` refuses an outcome that
  is not one of `passed failed error skipped passed_on_rerun`.
- Same-commit proof is keyed on (commit, environment) and needs the pass
  and the failure to come from different runs: matrix legs and duplicate
  test ids no longer "prove" flakiness. New `flakebox record --env NAME`,
  stored per run, exported and imported, and part of the duplicate-report
  check; the Action records `--env`, from its new `env` input or
  `<db-key>-<runner.os>`.
- Failure-mode signatures keep short integers and digits inside
  identifiers (`assert 404 == 200` vs `500`, `HTTP 503` vs `401`, `user_1`
  vs `user_2`); only decimals, time/percent units, numbers after `:`, 4+
  digit numbers, hex and UUIDs fold. Each mode carries one raw `example`.
- A Surefire retry (`passed_on_rerun`) is one proof, not also a
  same-commit one; it counts as a pass and not in the flake rate (the run
  ended green), while still making the test flaky and breaking a streak.
- Read commands refuse a zero-byte file or a SQLite database without
  flakebox's tables (`is not a flakebox database`, exit 2) and leave it
  untouched; before, the schema was written into it and the report said
  "No runs recorded yet".
- A `<flakyError>` / `<failure>` with no `message` and no text uses its
  `type` attribute as the message.

### Compatibility
- Older flakebox versions that import a 0.5.0 export do not know the
  `passed_on_rerun` outcome: they ignore those results as evidence.
- `detect.stats()` takes optional `commits` (strings or (commit, env)
  tuples), `messages` and `run_ids`; existing calls are unchanged.
- The `runs` table gains an `env` column (added on open); exports gain
  `runs[].env`. Older flakebox ignores the field on import.
