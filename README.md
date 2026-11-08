# Flakebox (`flakebox`)

**Find, prove and quarantine flaky tests from the JUnit XML you already
have — one SQLite file, zero dependencies, no account.**

Flaky tests waste CI time and erode trust in every red build. Hosted
services (Trunk Flaky Tests, Datadog Test Optimization, Buildkite Test
Engine) solve this as a service; flakebox is the free, self-hosted
alternative: ingest JUnit XML, detect flakiness statistically, **prove** it
when the same commit both passed and failed, quarantine the flakes, and get
told when they're stable enough to come back.

## Quick start (60 seconds, synthetic example)

> **Which version do you get?** PyPI has 0.4.5 (checked 2026-11-07); the
> proof, outage, scope, cost, triage and stdin features below are 0.6.0,
> which is not published yet. Until it is, install from this repository:
> `pip install git+https://github.com/calasdan-sketch/flakebox`. Until
> then the `pip install "flakebox>=0.6"` line below stops with "no matching
> distribution" (0.4.5 would give different output). See `CHANGELOG.md`.

```bash
pip install "flakebox>=0.6"   # not on PyPI yet: see the note above
# two synthetic CI reports of the same commit: run 1 had a failing login
# test and a Maven Surefire test that needed its built-in retry; run 2 was
# the re-run that went green (the retry happened again)
cat > run1.xml <<'EOF'
<testsuite name="demo">
  <testcase classname="tests.test_api" name="test_login" time="1.2">
    <failure message="ConnectionError: port 5432 refused after 30.2s"/>
  </testcase>
  <testcase classname="tests.test_api" name="test_logout" time="0.1"/>
  <testcase classname="com.acme.CartTest" name="checkout" time="0.4">
    <flakyFailure message="expected: 200 but was: 503"/>
  </testcase>
</testsuite>
EOF
cat > run2.xml <<'EOF'
<testsuite name="demo">
  <testcase classname="tests.test_api" name="test_login" time="1.2"/>
  <testcase classname="tests.test_api" name="test_logout" time="0.1"/>
  <testcase classname="com.acme.CartTest" name="checkout" time="0.4">
    <flakyFailure message="expected: 200 but was: 503"/>
  </testcase>
</testsuite>
EOF
flakebox record --junit run1.xml --commit=abc123
flakebox record --junit run2.xml --commit=abc123
flakebox report
```

The first part of what the last command prints (a `Cost` line and the
proof legend follow):

```
## Flaky (pass AND fail - quarantine candidates)
| test | flake rate | fails/passes | runs | proof | top failure |
|---|---|---|---|---|---|
| `tests.test_api::test_login` | 50% (9-91%) | 1/1 | 2 | same commit | ConnectionError: port N refused after Ns |
| `com.acme.CartTest::checkout` | 0% (0-66%) | 0/2 | 2 | passed on retry x2 | expected: 200 but was: 503 |
```

(`checkout` never ended red - its rate is 0% - but the runner had to
retry it in both runs. The interval is a 95% Wilson interval: two runs
cannot tell 50% from 9% or 91%.) Two runs were enough: the same code gave
both answers, so no amount of extra history could make these tests less
flaky (see [Proof of flakiness](#proof-of-flakiness)). Without proof, a
test needs `--min-runs` (5) executed runs before it is called flaky. The
test suite runs this block and compares its output with the table above.

## New in 0.6.0 (unreleased): the numbers

Re-run it: `python benchmarks/accuracy.py --check` (seeded, about 20 s,
output committed in `benchmarks/RESULTS.txt`). 400 simulated tests of each
kind with known ground truth, 60 runs each; "legacy" is the 0.5 rule (a
pass and a failure in the window = flaky, ten passes = stable).

| | legacy | 0.6 |
|---|---|---|
| flake precision (called flaky and is) | 61.5% | 100% |
| real regressions quarantined as flaky | 100% | 0% |
| regressions named as a break | 0% | 100%, after a median of 3 runs |
| flaky recall (any rate 2-50%) | 79.9% | 93.5% |
| still-flaky quarantined tests told "release" | 35.5% | 15.2% |
| retry-masked flake (pytest-rerunfailures) seen in one run | 0% | 100% |
| always-red test with `--reruns` misread as flaky | 100% | 0% |
| healthy tests called flaky after 3 CI outages + green re-runs | 99% | 0% |
| real flakes still found in that suite | 96% | 97% |

What the table does not say: it is a simulation, so it shows the rules
separate the cases, not how common each case is in your suite. A flake
that starts with a long streak of failures looks like a break until a
pass arrives (median 4 runs to the right label vs 3 before). A flake under
about 6% cannot be shown fixed inside the 50-run window, which is why 15%
of still-flaky tests are still told "release".

- **Break vs flake.** A failure rate that stepped up at one run and stayed
  high is `regressed`, with the last good and first bad commit to bisect
  between; it is never auto-quarantined. `--model legacy` restores 0.5.
  Rates carry a 95% Wilson interval (`25% (5-70%)`).
- **Release needs evidence.** A quarantined test is "stable" after as many
  passes as it takes to see its old failure rate again (at least
  `--stable-runs`, at most the window).
- **Retries in the file.** pytest-rerunfailures writes failed attempts as
  bare `<testcase>` elements (checked against 16.7); gotestsum
  `--rerun-fails` writes a failure then a pass. Both are now read as a
  retry, an always-red test is one failure, and `record --junit a.xml
  b.xml` merges shards into one run.
- **Quarantine with an owner and an end date.** `quarantine --owner dana
  --expires-days 30`; an expired entry leaves the set (the test runs and
  can fail the build) and is named; `renew`, `--auto-release`. The pytest
  plugin lists what it skipped, with owner and expiry, at the end of every
  run, and stops applying an expired entry even if never regenerated.
- **Other runners.** `quarantine --format jest|go|maven|deselect` prints the
  runner's own arguments. Checked against Jest 29 + jest-junit, Go 1.24
  `-skip` and Surefire 3.2.5 `-Dtest=!Class#method`; ids a runner cannot
  express (Go subtests, parameterised Java cases) are named on stderr and
  keep running. Note Surefire leaves excluded tests out of its XML.
- **`flakebox triage --junit report.xml`** (run before `record`): per failed
  test, "known flake, rate 12% (6-22%), owner X, tracking since D" or "NEW
  failure, probably real" or "BROKEN". Markdown with a hidden marker for a
  PR comment, `--format json`, `--exit-code`. The Action runs it into the
  job summary (`triage-output` writes the comment body; posting it is your
  step, with a token you trust, not on fork code).
- A rough root-cause family (`network`, `timing`, `resource`,
  `concurrency`, `shared-state`, `time-or-random`) from the message text:
  a hint, `unknown` when nothing matches.

- **CI outages are not evidence.** A run in which half or more of at
  least twenty executed tests failed (a database down, a broken runner) is left out of
  every verdict, `report` names it, and `triage` refuses to judge a report
  like that (it exits 1 under `--exit-code`: the build stays red). Without
  this, an outage plus the re-run that went green made every test of the
  suite "proven flaky, same commit" and `quarantine` skipped them all.
  `--outage-share 0.8` changes the line, `0` turns it off. Trunk documents
  the same idea as [Infrastructure Failure
  Protection](https://docs.trunk.io/flaky-tests/infrastructure-failure-protection).
  Only whole-run outages are recognised: an outage that fails 30% of the
  tests looks like 30% flaky tests.
- **Scope.** `--branch main` (only runs recorded with that `--branch`) and
  `--since-days 14` on `report`, `quarantine`, `history`, `triage`: "what
  is flaky on main this fortnight". Runs recorded without a branch are
  left out when `--branch` is given. The scope applies to everything the
  command decides, including `quarantine --auto-release` and
  `unquarantine --all-stable`: a test that is stable on main is released
  even if it still flakes on other branches.
- **What flakes cost.** `report` adds one line: of the newest 50 runs,
  how many ended red and how many of those had no failing test except
  flaky or quarantined ones, and the tests that were the only failure in
  the most runs. JSON: `impact`, and `red_runs` / `red_alone` per flaky
  test. (Trunk's dashboard shows the same kind of number, "PRs impacted by
  flaky tests", per its [overview](https://docs.trunk.io/flaky-tests/overview).)
- **`flakebox prune --keep-runs 200`** (or `--older-than-days 90`, which
  still keeps the newest `--keep-runs`, default 100): the database no
  longer grows forever. `--dry-run` first; `--vacuum` shrinks the file.
  The quarantine set is never touched.
- A test whose id is empty or longer than 4096 characters is skipped with
  a warning (a stray `<testcase/>`, or a hostile report); `import` refuses
  such an id.
- `triage` no longer says "BROKEN, re-running will not help" for a test
  that has failed once or twice and never passed (a new test): that is
  "not enough history".

## How it compares

Only what each project documents; follow the links. "—" means the linked
page does not describe it, not that it is impossible.

| | flakebox | [Trunk Flaky Tests](https://docs.trunk.io/flaky-tests/overview) | [Datadog Flaky Test Mgmt](https://docs.datadoghq.com/tests/flaky_management/) | [Buildkite Test Engine](https://trunk.io/compare/trunk-vs-buildkite) | [flakewall](https://github.com/cicatriiz/flakewall) | [pytest-rerunfailures](https://pypi.org/project/pytest-rerunfailures/) |
|---|---|---|---|---|---|---|
| Self-hosted, no account | yes (SQLite file) | no (SaaS) | no (SaaS) | no (SaaS) | yes (YAML file) | yes (plugin) |
| Input | JUnit XML, any runner | "language-, environment-, and framework-agnostic" | — | collectors; JUnit XML | JUnit XML | pytest only |
| Long-run statistical detection | yes (window of 50 runs) | yes (threshold monitor) | yes (failure-rate policies) | yes (flakiness score) | pass/fail flips across given reports | no (retries only) |
| Same-commit / retry proof | yes, both | pass-on-retry | — | pass-on-retry | — | — |
| Separates broken from flaky | yes | yes | yes | — | — | n/a |
| Quarantine that keeps running tests | yes (`--mode xfail`) | yes | yes | Buildkite Pipelines only | yes (guard list) | n/a |
| Leaves quarantine when fixed | tells you (stable streak) | configurable recovery period | yes ("Fixed" state) | — | TTL expiry | n/a |
| Failure grouping | normalized messages | AI clustering by stack trace | AI root-cause categories | — | — | — |
| Tells a new break from a flake | yes (change point) | "broken" tests defined; onset not described | — | — | — | n/a |
| Confidence interval on the rate | yes (Wilson) | not mentioned | — | — | — | n/a |
| Quarantine owner and expiry | yes | monitor mutes expire ([detection](https://docs.trunk.io/flaky-tests/detection)); owner not mentioned | owners taken from the CODEOWNERS file your runs report; expiry not described | — | TTL expiry | n/a |
| PR comment on a failure | text for your own step | yes (comments on flaky failures) | yes | yes | Slack, annotations | no |
| Ignores whole-run CI outages | yes (share of tests failed) | yes ([Infrastructure Failure Protection](https://docs.trunk.io/flaky-tests/infrastructure-failure-protection)) | — | — | — | n/a |
| Branch-scoped detection | yes (`--branch`) | yes ([branch scoping](https://docs.trunk.io/flaky-tests/detection)) | — | — | — | n/a |
| Impact numbers (builds hit) | red runs, red only by flakes | PRs impacted / rescued | — | — | — | n/a |
| Ticketing, dashboards | no | yes | yes | yes | — | no |

The three newest rows were checked against Trunk's pages only; the
Datadog, Buildkite and flakewall pages were not re-read for them, so their
cells are "—", not "no". The "owner and expiry" row was re-read for Trunk
(detection page) and Datadog (flaky management page) on 2026-11-08; the
Trunk Flaky Tests overview and the Buildkite and flakewall pages were not
re-read in that pass. flakebox does not read a CODEOWNERS file: `--owner`
is typed by hand.

The hosted tools do much more around the workflow (PR comments, tickets,
ownership, dashboards); flakebox is for teams that want the detection and
the quarantine without sending test data anywhere.

## Install

Zero dependencies — Python 3.10+ stdlib only. Tested here on 3.11, 3.12
and 3.13 (Linux); 3.10 and Windows/macOS are only exercised by the CI
workflow in this repository, which has not been seen to run.

```bash
pip install git+https://github.com/calasdan-sketch/flakebox   # 0.6.0
# once 0.6.0 is on PyPI:  pip install flakebox
flakebox --version
```

Source and issues: https://github.com/calasdan-sketch/flakebox

## Usage

```bash
# in CI, after your test step (pytest --junitxml=reports/junit.xml):
flakebox record --junit reports/junit.xml --commit="$GITHUB_SHA"

# a report can also come from standard input (`-`), e.g. from a runner that
# prints JUnit: some-test-runner --junit | flakebox record --junit - --commit="$SHA"

# what is flaky?
flakebox report
flakebox report --format json
flakebox report --format github    # ::warning / ::error lines: findings show
                                   # on the GitHub Actions run page

# is the install and the database healthy? (changes nothing; exit 1 if not)
flakebox doctor

# quarantine the flaky set for pytest:
flakebox quarantine --format pytest -o .
python -m pytest -p flakebox_quarantine   # flakes are skipped, build stays green

# ...or keep running the flakes without letting them fail the build, so
# they keep recording results and can earn their way back out:
flakebox quarantine --format pytest --mode xfail -o .

# the full quarantine set as shell-quoted pytest --deselect args (best
# effort, see below; eval parses the quoting) or as JSON for other runners
eval "pytest $(flakebox quarantine --format deselect)"
flakebox quarantine --format json

# when a quarantined test stabilizes, the report tells you:
flakebox unquarantine --test "pkg.Class::test_x"
flakebox history --test "pkg.Class::test_x"   # per-test run history, same
                                              # thresholds/status words as report

# only what is flaky on main in the last two weeks
flakebox report --branch main --since-days 14

# keep the database small: newest 200 runs only (look first with --dry-run)
flakebox prune --keep-runs 200 --dry-run

# carry the history around (CI artifact -> laptop, job -> aggregator):
flakebox export --out flakebox-export.json
flakebox import flakebox-export.json           # merges; re-import adds nothing
```

`--db PATH` picks the database and goes before **or** after the
subcommand: `flakebox --db ci.db report` and `flakebox report --db ci.db`
are the same command. Default `~/.flakebox/history.db`
(`%USERPROFILE%\.flakebox\history.db` on Windows). A `--db` that is not a
SQLite database is a clean `error: cannot use database ...`, exit 2.
So are the other arguments flakebox cannot use: each ends in an `error:`
line and exit 2, never a traceback. That covers an `-o` that is a file or
cannot be created, an integer option that reaches the database
(`--retire-after`, `history --limit`) outside the 64-bit range SQLite
stores (-9223372036854775808 to 9223372036854775807), and a `--commit`,
`--branch` or `--test` that is not valid UTF-8 text (a stray byte in the
command line).

`report`, `history`, `export` and `triage` only read, so they also work on
a database you cannot write to (a read-only mount, someone else's file); a
database in WAL mode on a read-only folder is read from a temporary copy.
Commands that change the history say so and exit 2. A report larger than
512 MB is refused. Any other operating-system error (a home folder that is a
file, a full disk) is one `error:` line and exit 2, Ctrl-C is exit 130.
`quarantine -o` and `export --out` write the whole file or leave the old one
in place, so a step that reads them never sees half a file.

`report`, `quarantine`, `history`, `export` and `unquarantine` need a
database that exists: a mistyped `--db` is `error: no flakebox database
at ...`, exit 2, and no file is created (before 0.5.0 it created an empty
one and reported "No flaky tests detected"). `record` and `import` create
it. A database with no runs in it says `No runs recorded yet`.
`unquarantine` of a test that is not quarantined says so on stderr.
`unquarantine --all-stable` / `--all-retired` release every quarantined
test the report would list as stable / retired (they take the same
threshold options as `report`). A read command also refuses a `--db` that
exists but is not flakebox's: a zero-byte file or another program's
SQLite database is `error: ... is not a flakebox database`, exit 2, and is
left untouched (it is opened read-only to check).

`flakebox record` hashes the report: recording the same file for the
same commit twice says `already recorded as run N` and adds nothing
(`--force` records it anyway), so a retried CI step cannot double-count.
Nested `<testsuite>` elements (surefire aggregates) are read, `time="0,5"`
is 500 ms, and a `time` that is not a finite, non-negative number
(`fast`, `inf`, `nan`, `-5`, `1e300`) is recorded as 0 with a warning
instead of rejecting the report. A report that declares a `DOCTYPE` or an
`ENTITY` is refused (exit 2) as a possible XML bomb, before anything is
expanded; text that merely mentions `<!DOCTYPE html>`, such as captured
output in a CDATA section, is fine.

A report with no test cases at all (`<testsuite tests="0"/>`, or a file
written before the tests ran) is not recorded. It is nearly always a test
step that broke, and a run without tests makes every test look absent:
three of them in a row retire the whole suite, and `report` says "No flaky
tests detected". `record` prints a warning on stderr and exits 0, so a
build that really ran no tests (docs only) is not failed. `--allow-empty`
records the report anyway; it then counts like any other run. Empty runs
that an earlier flakebox recorded stay in the history (`flakebox prune`
deletes old runs) and stop mattering once `--retire-after` (3) real
runs have followed, or at once with `--retire-after 0`.

`flakebox quarantine` is idempotent and safe to run on every build: it
adds the current flaky set (never re-stamping tests already in
quarantine) and always emits the **whole** quarantine set, not just the
newly added tests. The one-line summary (`quarantined 1 new test(s); 3
in quarantine.`) goes to stderr for `--format deselect`, so stdout is
only ever the `--deselect` arguments.

Run the plugin with `python -m pytest -p flakebox_quarantine`, not as the
bare `pytest` command: `-p` imports `flakebox_quarantine` at start-up, and
only `python -m pytest` puts the current directory (where `-o .` wrote the
plugin) on `sys.path`. The bare command fails with an `ImportError` (`No
module named 'flakebox_quarantine'`). If `-o` wrote the plugin to another
directory, put that directory on `PYTHONPATH` first
(`PYTHONPATH=ci python -m pytest -p flakebox_quarantine`; `set
PYTHONPATH=ci` in `cmd.exe`, `$env:PYTHONPATH = "ci"` in PowerShell); with
it set, the bare `pytest` command works too.

`--format deselect` is **best effort**: JUnit ids are not pytest node
ids, so flakebox maps the common pytest shapes
(`pkg.module.Class::test_x` → `pkg/module.py::Class::test_x`,
`pkg.module::test_x` → `pkg/module.py::test_x`) and pytest ignores a
`--deselect` that matches nothing. A lowercase class name, a
`python_files` pattern other than `*.py`, or a non-pytest producer breaks
the guess, and pytest's `--deselect` is a *prefix* match (`--deselect
t.py::test_x` also drops `test_xy` and `test_x[1]`); the generated plugin
(`--format pytest`) matches whole names and path components instead (see
below) and is the reliable path. The line quotes each argument for
the shell (POSIX quoting; `cmd.exe` quoting on Windows), so the shell
has to parse it once more: `eval "pytest $(flakebox quarantine --format
deselect)"` hands pytest every id as one argument, even
`test_param[a b]` or one containing `$(...)`. A bare `pytest
$(flakebox quarantine --format deselect)` does not: command
substitution splits the output at whitespace and never removes the
quotes in it, so an id with a space or a shell character arrives in
pieces with the quotes still attached (ids without either are fine).
PowerShell has no `$(...)` word splitting, so `Invoke-Expression "pytest
$(flakebox quarantine --format deselect)"` is the counterpart of `eval`,
but it is **untested**: the Windows line is quoted for `cmd.exe`, which
leaves `;`, `&`, `,`, `$`, backticks and parentheses bare, and PowerShell
may parse those itself (an id that contains one may be split, or even
run). If an id can contain one, use the plugin.

On Windows the `--format deselect` line is written with a plain LF ending,
not CR LF: text-mode output would end the last id with a carriage return,
which Git-Bash's `$(...)` keeps (the id then matches nothing). That is
simulated in the tests with a text stream that writes CR LF; it has not
been run on Windows.

The plugin matches a test to a quarantined id by name and by whole path
components, in either spelling (`tests/test_mod.py::TestA::test_x` and
`tests.test_mod.TestA::test_x` are the same test): the names, with any
`[parameters]`, must be equal, and so must the module path and class
names, except that one side may lack leading directories, because CI and
your machine can have different rootdirs. So `test_mod.py::test_x` is the
quarantined `tests.test_mod::test_x`, but `pkg_a/test_util.py::test_x` is
never `pkg_b/test_util.py::test_x`. When the *recorded* id is the shorter
one, it cannot say which directory it came from and every test that ends
the same way matches: record and test from the same rootdir. Parametrised
ids are matched whole: quarantining `test_version[1.5]` skips exactly that
case, never `test_unrelated[0.5]` or `test_version[2.0]`.

Example report:

```
## Flaky (pass AND fail — quarantine candidates)
| test | flake rate | fails/passes | runs |
|---|---|---|---|
| `tests.test_a.TestA::test_flaky` | 50% | 3/3 | 6 |

## Consistently failing (broken, not flaky — fix, don't quarantine)
- `tests.test_b::test_broken` (6 failures, 0 passes)

## Stable — ready to un-quarantine
- `tests.test_c::test_old_flake` (12 consecutive passes)

## Retired (absent from the last 3 runs — deleted or renamed, not counted)
- `tests.test_d::test_removed` (was failing; last seen run 41, commit 9f3c2a1)
```

(The flaky table also has the `proof` and `top failure` columns shown in
the quick start; trimmed here.)

## How detection works

No ML, fully explainable. Only *executed* runs count — a skipped run is
not evidence either way, so it never pushes a test over `--min-runs` and
never breaks a pass streak. "Newest" always means the newest recorded
time of a run (its row id only breaks a tie), so merging an older export
into a DB never makes old runs look recent.

- **flaky**: at least one pass *and* at least one failure (`failed` or
  `error`) across ≥5 executed runs (`--min-runs`), and not currently on
  a pass streak of ≥10 (`--stable-runs`).
- **recovered**: would be flaky, but the newest ≥10 executed runs all
  passed — it has recovered and is left alone, so quarantining it,
  releasing it and re-quarantining it from the same stale failures can't
  loop. `report` leaves it out of the flaky table and `flakebox history`
  says `recovered (18 consecutive passes)`: one `classify()` decides the
  word for every command, and `history` takes the same `--min-runs`,
  `--stable-runs` and `--retire-after` flags as `report`.
- **failing** (the "Consistently failing" section): ≥5 executed runs and
  never a pass. Broken, not flaky — different problem, don't quarantine
  it. `flakebox history` labels it `failing` and shows no flake rate.
- **stable**: a quarantined test whose newest ≥10 executed runs all
  passed — the report tells you to un-quarantine it.
- **retired**: a test with history that appears in none of the newest 3
  recorded runs (`--retire-after`, `0` disables) — deleted or renamed.
  It is listed on its own with where it was last seen and counted
  nowhere else, so a test you removed does not stay "consistently
  failing" for the rest of its 50-run window. One or two partial runs
  (someone recorded a single file) do not retire anything. A retired
  test still in quarantine is flagged with the `unquarantine` command
  to run.
- Everything else (always passing, or too few executed runs) is not
  reported.

The flake rate is the share of executed runs that ended red (`failed` or
`error`); a run that passed only on a retry ended green and is not
counted in it, it is counted in the `proof` column instead. The `runs`
column is executed runs. History lives in SQLite (`--db` to override).

### Proof of flakiness

Google defines a flaky result as "a test that exhibits both a passing and
a failing result with the same code"
([Google Testing Blog, 2016](https://testing.googleblog.com/search/label/John%20Micco)).
flakebox records which commit every run came from, so it can check exactly
that, and it reads the retry evidence some runners write:

- **same commit**: the test passed in one run and failed in a
  *different* run of the same `--commit` **and the same `--env`**. A CI
  "re-run" of a red build gives this for free. Two results inside one run
  (a duplicate test id, e.g. jest-junit names without the file path) never
  count, and neither do runs from different environments: a test that
  passes on Linux and fails on Windows at one commit has a platform bug,
  not a flake. Set `flakebox record --env NAME` on every matrix leg (the
  Action does it for you: its `env` input defaults to
  `<db-key>-<runner.os>`; set it per combination, such as
  `${{ matrix.os }}-py${{ matrix.python }}`, when one OS runs several
  Python versions). Runs recorded without `--env` share one environment.
- **passed on retry**: Maven Surefire / Failsafe with
  `rerunFailingTestsCount` write a test that failed and then passed as a
  `<testcase>` with `<flakyFailure>` / `<flakyError>` children
  ([Surefire docs](https://maven.apache.org/surefire/maven-surefire-plugin/examples/rerun-failing-tests.html)).
  flakebox records it as `passed_on_rerun`: one executed run that ended
  green, so it counts as a pass and not in the flake rate, but it makes the
  test flaky, is one `passed on retry` proof (never also a same-commit
  one), and breaks a pass streak. A test that failed
  every retry (`<failure>` plus `<rerunFailure>`) is a plain failure.

A flaky test with proof is reported (and `quarantine`d) with fewer than
`--min-runs` executed runs, and ranks first; the `proof` column and
`flakebox history` say which proof. A *recovered* test (newest
`--stable-runs` runs all passed) stays recovered either way. JSON output
carries `same_commit_flips`, `same_run_flips` and `proven` per test.

`--ignore-commits` (on `report`, `quarantine` and `history`) turns the
same-commit proof off. Use it when the DB holds local runs from an
uncommitted worktree, or runs that all used one placeholder `--commit`:
then "the same commit" was not the same code. Runs recorded without
`--commit` never count as the same commit.

### Failure modes

Each failing run's message (the `message` attribute; else the first line
of the element's text; else its `type`, which is what Surefire leaves for
an exception without a message) is folded into a signature: only values
that change from run to run become `N` - numbers with decimals or a time
or `%` unit (`30.2s`, `3000 ms`), numbers after a `:` (ports, line
numbers), numbers of four or more digits, `0x` addresses and UUIDs -
whitespace is collapsed, first line only. So `timeout after 30.2s` and
`timeout after 31.7s` are one mode, while `assert 404 == 200` and `assert
500 == 200`, `HTTP 503` and `HTTP 401`, `user_1` and `user_2` stay
apart. The report shows each flaky or failing test's most common mode,
`history` lists the top three with counts (and each failed run's
message), and the JSON has `failure_modes: [{"message", "count",
"example"}]`, where `example` is the newest raw message of that mode. It is string folding,
not clustering: two different stack traces with the same first line are
one mode.

### Untrusted text is printed safely

Test ids, failure messages, commits and branches come from whoever wrote
the test or pushed the branch. Every text output escapes control
characters, bidi overrides and zero-width characters (`\x1b`, `\u202e`,
`\u200b`), so a test id cannot clear your terminal or disguise itself as
another id. In the markdown report a `|` in an id is escaped (it would
otherwise split the table cell on GitHub) and backticks get a longer code
fence. The suggested `flakebox unquarantine --test ...` commands are
quoted so that pasting one runs flakebox and nothing else. On POSIX
shells that is single-quoting (`shlex.quote`), which is safe for every
id. On Windows no quoting is safe in both `cmd.exe` and PowerShell for
every character, so an id is only put in the command, in double quotes,
when it consists of letters, digits, spaces and `_ . : / [ ] - , = + @ #
~`. For any other id (one with `&`, `%`, `!`, `$`, a backtick, `"`, `\`),
and on every platform for an id with `|`, a backtick or a control
character, the report suggests a command that needs no id instead:
`flakebox unquarantine --all-stable --stable-runs N` or `--all-retired
--retire-after N`, which release every test the report lists in that
section. JSON output escapes all of this already. The
`--format deselect` line is the exception by design: it must be the exact
ids, quoted for the shell.

### Quarantine modes

The generated pytest plugin reads `flakebox_quarantine.json` (the sorted
ids, the mode and a count; no timestamp, so regenerating an unchanged set
rewrites identical files and `git` shows no diff):

- `--mode skip` (default): quarantined tests are skipped. They record no
  result, so they cannot become *stable* on their own — run them
  somewhere non-blocking (a separate job) and `flakebox record` that, or
  use xfail mode.
- `--mode xfail`: quarantined tests still run as non-strict `xfail`,
  so they can never fail the build, but their real pass/fail lands in
  the JUnit report (`flakebox record` maps the plugin's xfail back to a
  failure) and the report can tell you when they have stabilised.

The end-of-run list of quarantined tests is also printed under
`pytest-xdist` (`-n 2`): the worker processes mark the tests, and the
process that prints the summary rebuilds the list from the finished
reports. (Before this version the list was silently empty under xdist.)
A missing or damaged `flakebox_quarantine.json` stops the run with one
line ("cannot read the quarantine file ... regenerate it") instead of a
traceback. **The plugin is a generated file: after upgrading flakebox, run
`flakebox quarantine --format pytest` again to get these fixes.** The
xdist part was run with pytest-xdist 3.x and pytest 8.x in a scratch
environment; other versions were not tried.

### Export / import

`flakebox export --out FILE` writes the whole DB (runs with results, and
the quarantine set) as one JSON document. `flakebox import FILE...`
merges exports into a DB: a run already present (same commit and same
report hash) is skipped, so importing the same file twice, or into the
DB it came from, adds nothing; quarantine entries merge as a set. Runs
recorded without a report hash (flakebox < 0.3, or through the Python
API) carry a content **fingerprint** (`legacy:` + a digest of commit,
timestamp and results) instead, stamped when the DB is opened, so they
are recognised too. Imported runs keep their original timestamp, and
the newest-runs windows (the pass streak, `--retire-after`, `history`)
follow timestamps, not the order rows were added; a run exported
without a timestamp is imported as the oldest. A malformed export is
refused as a whole before anything is written: every field is checked
first (types, finite numbers that fit a 64-bit integer, text UTF-8 can
encode, `"flakebox_export": 1` exactly) and the error names the first bad
one (`error: cannot import ...: runs[0] must be an object`, exit 2).
A path that cannot be read (a directory, no permission) and JSON nested
too deeply to parse are the same one-line error and exit 2, and so is an
`export --out` that cannot be written.
This is how CI's history reaches a laptop, and how per-job DBs of a
matrix build become one (see the Action).

## GitHub Action

`action.yml` is a composite action: restores the DB from cache, records
the JUnit report, posts the flakebox report to the job summary, and —
optionally — quarantines the flaky set and exports the history as
artifact-ready files.

```yaml
- uses: calasdan-sketch/flakebox@main
  with:
    junit: reports/junit.xml
    min-runs: "5"          # -> flakebox report --min-runs 5
    fail-on-flaky: "true"
    quarantine-output: flakebox/quarantine.json
    export-output: flakebox/history.json
- uses: actions/upload-artifact@v4
  with:
    name: flakebox
    path: flakebox/
```

`@main` is this repository's default branch. A `@v1` reference works only once a
release is tagged `v1`; until then use the branch, or pin a commit SHA.

| input               | default    | what it does                                  |
|---------------------|------------|-----------------------------------------------|
| `junit`             | (required) | path to the JUnit XML → `flakebox record --junit` (a report with no test cases is warned about, not recorded) |
| `db-key`            | `flakebox` | cache key prefix for the history DB           |
| `min-runs`          | `5`        | executed runs before "flaky" → `flakebox report --min-runs` |
| `fail-on-flaky`     | `false`    | fail the step when flaky tests are found that are not quarantined |
| `quarantine-output` | (off)      | run `flakebox quarantine --format json` after the report and write the whole set here |
| `export-output`     | (off)      | `flakebox export --out` the history DB here   |

**The acknowledgement loop.** The history DB lives in the CI cache, where
nobody can run `flakebox quarantine` by hand — so on its own,
`fail-on-flaky: true` fails *every* build from the first flake. With
`quarantine-output` set, the action quarantines the flaky set in the
history DB right after the report (before the fail step): a new flake
fails exactly one build, is acknowledged from the next run on, and the
JSON file names it. Then, on a laptop:

```bash
gh run download --name flakebox              # quarantine.json + history.json
flakebox import flakebox/history.json         # CI's history, locally
flakebox quarantine --format pytest -o .      # flakebox_quarantine.{py,json}
git add flakebox_quarantine.py flakebox_quarantine.json && git commit
```

and run the suite with `python -m pytest -p flakebox_quarantine` (skip
mode) or `--mode xfail` so the quarantined tests keep reporting and can
earn their way back out. When the report says a test is stable,
`flakebox unquarantine --test ...` locally, regenerate the plugin, commit.

Input names use dashes everywhere (`min-runs`, never `min_runs`); the test
suite reads `action.yml` and checks that every referenced input is
declared, every declared input is used, and every CLI flag it passes
exists. Matrix builds: see the cache-race note at the top of `action.yml`
(per-job DBs, then an aggregator job that `flakebox import`s every job's
export).

**No expression ever reaches a shell.** GitHub pastes the value of a
`${{ ... }}` expression into a `run:` script *before* bash parses it, so a
branch named `x";touch${IFS}pwned;echo"y` (a legal git ref) would run a
command in your job. The action passes every input and `github.*` value
through the step's `env:` and reads it as a quoted variable
(`"$FB_BRANCH"`), so the shell only ever sees a string. Each option takes
its value as one word, `--branch="$FB_BRANCH"`, so a value that starts
with `-` (a ref or a path can) is still that option's value and never the
start of another option. The test suite scans `action.yml` for `${{`
inside any `run:` and for an option and its value written as two words,
and runs each script under bash with hostile values and with values that
start with `-`. The two `actions/cache` steps are first-party
and use the `v4` tag, not a commit SHA; pin them in a fork if your policy
requires it.

## Limitations

- **Recency is wall-clock time.** "Newest" is when a run was recorded
  (an imported run keeps the time it was exported with); runs recorded in
  the same second tie and fall back to the order they were added, and
  machines whose clocks disagree order their merged runs by those clocks.
- **`--format deselect` is a guess** at pytest node ids (see above); the
  generated plugin is the reliable path, `eval` is needed for ids with a
  space or a shell character, and the PowerShell form is untested.
- **Any DOCTYPE is refused**, harmless or not: JUnit reports never need
  one, and refusing them all keeps the XML-bomb check simple.
- **The Action's cache steps use the `v4` tag**, not a commit SHA (above).
- **Same-commit proof trusts `--commit` and `--env`.** A placeholder
  commit reused for different code, matrix legs recorded without distinct
  `--env` values and then merged, or a test that broke because something
  outside the repo changed between two runs of one commit, are reported as
  proven flaky. `--ignore-commits` turns the proof off. Runs recorded
  before 0.5.0 have no environment and share one.
- **Retry proof is read from Surefire/Failsafe's `flakyFailure` /
  `flakyError` only.** Other runners' retry output (pytest-rerunfailures,
  jest `retryTimes`, ...) is not recognised as a retry; whatever they write
  as the final result is recorded.
- **Failure modes fold text, they do not cluster** (see above).
- **The outage line is a judgement call.** Half of at least twenty tests is
  this project's choice, not a published figure; a suite that is more than
  half red on every run has no counted runs at all (`report` says so
  instead of "No flaky tests detected"), and a real break that fails more
  than half the suite is not counted as evidence until it is fixed or the
  line is moved. `--model legacy` applies the same filter; `--outage-share
  0` is the way to get the 0.5 numbers.
- **`prune` deletes history for good** (no undo; `export` first if in
  doubt). A pruned run's report hash is gone, so re-recording that same
  report adds it again.
- **Speed.** A suite of twenty thousand tests recorded 40 times (800,000 results) takes about 15 s for
  `report` on the machine this was measured on; the work is per test, not
  cached. Round 4 measured three thousand tests recorded 120 times (360,000
  results, a 29 MB file): `report` 8-9 s, `history --test` 0.5 s, recording
  one 3,000-test report 0.6 s. Most of the `report` time is one SQL window
  query; `prune --keep-runs 50` is the cure until that is made faster.
- **Windows and macOS were not run by the author of 0.6.0.** The code
  avoids shells, signals and POSIX-only calls, writes UTF-8 with LF line
  ends and has tests that simulate a closed Windows pipe, but a real
  Windows run has not been seen by anyone reading this. The CI workflow
  (`.github/workflows/ci.yml`) is the first place that will tell.
- **No type information is shipped** (no `py.typed`): the code is not
  checked by a type checker, so it does not claim to be typed.
- **A first-ever build with an empty report fails the Action's report
  step**: nothing was recorded, so there is no database to report on
  (`error: no flakebox database`). The next build that runs tests creates it.

## Tests

```bash
python3 -m unittest discover -s tests   # no network, stdlib only
python3 -m pytest -q                    # same suite
python3 benchmarks/accuracy.py --check  # the accuracy numbers (about 20 s)
python3 benchmarks/mutants.py           # break the code on purpose; the
                                        # tests must notice (about 6 min)
```

The output formats are pinned by golden files in `tests/golden/`; after an
intended change, regenerate them with `FLAKEBOX_UPDATE_GOLDEN=1` and read
the diff. The tests that run real pytest-xdist skip themselves when it is
not installed.

(The source distribution carries `benchmarks/`, so its own tests pass.)

No PyYAML anywhere (the tests read `action.yml` with a tiny flat reader
and prove `import flakebox` works with `yaml` blocked). Tests point
`HOME`/`USERPROFILE`/`APPDATA` at a throwaway directory, so they never
touch your real `~/.flakebox`. A few tests drive real `pytest` as a
subprocess to prove the mapped `--deselect` ids and the generated plugin
work on parametrised ids (skipped when pytest is not installed). On a
Windows console (designed for, not run here): stdout/stderr are
reconfigured to replace unencodable characters (the report's emoji on a
cp1252 console), and every text file is opened as UTF-8.

## License

MIT — see `LICENSE`. Copyright (c) 2026 Calas Automations Inc.
