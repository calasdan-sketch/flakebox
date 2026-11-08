# Round 5: checks the earlier rounds did not use

Version stays 0.6.0 (the registry still has only 0.4.5 and 0.4.4, checked
with `pip index versions flakebox` on 2026-11-08).

## How this was reviewed (honest)

No sub-agents could be spawned in this session, so one reviewer played
each role in turn. Every finding names the command that produced it.
Nothing was run on Windows or macOS. Nothing was published or pushed.

## Specialists and findings

| Role | Finding | Proof |
|---|---|---|
| Test-infrastructure / SRE engineer | The quarantine summary ("never silent") is **empty under pytest-xdist**: workers mark the tests, the printing process marked none. A run with `-n 2` skipped the quarantined test and said nothing. Fixed by rebuilding the list from the finished reports; expired ids too. | scratch venv with pytest + pytest-xdist: `python -m pytest -p flakebox_quarantine -q -n 2` before and after; `tests/test_round5.py::TestPluginProperties` |
| Test-infrastructure / SRE engineer | A big report is fine: 200,000 testcases (12 MB) record in 4.5 s and report in 4.0 s. | `time flakebox record` / `report` on a generated file |
| Pytest plugin author | A missing, damaged or wrongly typed `flakebox_quarantine.json` was a traceback from inside pytest (`JSONDecodeError`, or `AttributeError` for `"tests": [1]`). Now one `ERROR: flakebox: cannot read the quarantine file ...` line (a `UsageError`, so the run stops: fail closed). | edit the json, run pytest; `test_a_damaged_quarantine_file_stops_the_run_with_one_line` |
| Pytest plugin author | The plugin is a *generated* file, so every fix needs the user to regenerate it. Said plainly in README and CHANGELOG. A real entry-point plugin (idea 17) would remove this; not done (changes how every pytest run loads). | code read |
| Statistician | Wilson interval matches its definition (the set of rates whose score statistic is within 1.96): checked on 2,000 random (k, n), plus mirror symmetry. One defect: at 0% or 100% the edge was `0.9999999999999999`, inside its own estimate. Fixed (exact edges). | `TestStatProperties` |
| Statistician | Change-point scan is symmetric under swapping pass/fail (same split, same likelihood ratio) over 2,000 random series; a clean step is found exactly at the step; one early failure in 200 passes is not a step. | `TestStatProperties` |
| Statistician | `failure_signature` was not stable after the 160-character cut (could end in a space). Fixed. A truncated number at the cut (`:5` from `:5xx`) still folds differently on a second pass; harmless, not changed. | 20,000 random messages |
| CI flakiness researcher | Skipped and unknown outcomes are never evidence: sprinkling skips into 1,500 random histories changes no count, streak or verdict. Insertion order does not change a report (created_at decides): 4 shuffles, identical JSON. Export then import reproduces the report byte for byte. | `TestDetectProperties` |
| CI flakiness researcher | A regressed test used to say "bisect between them" without the command. It now prints `git bisect start BAD GOOD --`, refusing a commit that begins with `-` (git would read an option) or that cannot be quoted. | `TestBisectLine` |
| Upgrade tester (0.4.5 -> this tree) | The real 0.4.5 wheel (`pip download flakebox==0.4.5 --no-deps`) wrote a 14-run database and an export. This tree reads the database (migrated in place), judges it, imports the old export (14 runs, 2 quarantine entries; a second import adds 0). **Downgrade also works**: 0.4.5 read the file after this tree had added a run. One limit, already documented: a 0.4.5 database on a read-only mount cannot be read, because it needs the one-time upgrade. | scripted by hand in a scratch venv; `TestUpgradeFromOldRelease` rebuilds the 0.4.5 schema in the test |
| Maintainer of a competitor (Trunk, Datadog) | Re-read both pages (2026-11-08, `curl --compressed`). Trunk's detection page says a monitor *mute* expires and CI annotations exist; Datadog's flaky-management page says owners come from the CODEOWNERS file the runs report, and states Active / Quarantined states. The README "owner and expiry" cell was stale on both; corrected. Trunk's overview and the other two competitors were not re-read. | `curl` + text search |
| GitHub Actions user | No way to put findings on the run page. Added `report --format github` (`::warning` for flakes, `::error` for regressions, broken tests, expired quarantine). A hostile test name or message (ESC, bidi, `::error::`, `%0A`, newline) cannot start a second command. | golden file + `TestGithubAnnotations` |
| Support engineer | "Is it my install or my database?" had no answer. Added `flakebox doctor` (read-only, exit 1 on a problem). Covers a missing db, a foreign file, an empty file, a folder, a 0.4.5 db (reported as "upgraded on first use", not as a failure). | `TestDoctor` |
| QA / test-methodology expert | Mutation sanity: 17 hand-made breakages in the code that decides verdicts (`benchmarks/mutants.py`). First run: 16 killed, 1 survived (`MIN_BEFORE = 1`: nothing pinned it); test added; now all killed. | `python benchmarks/mutants.py` |
| QA / test-methodology expert | Golden files now pin every output format (`tests/golden/`: report md/json/github, history, triage, export, quarantine json twice, deselect line), with hostile text in the data. | `TestGoldenOutputs` |
| Release engineer | Author line already "Calas Automations Inc." in `pyproject.toml` and `LICENSE`; no email and no maintainers field (none invented). Added `flakebox.__author__` and a test that pins all three. No SARIF/JUnit tool metadata exists to fix. A BOM at the start of `cli.py` removed. Wheel METADATA shows `Author: Calas Automations Inc.` | `unzip -p dist/*.whl '*/METADATA'` |
| Hostile-input / locale | `LC_ALL=C`, `PYTHONIOENCODING=ascii`, non-ASCII ids, a bidi override, spaces in the db path and the output folder: record, report (markdown and json) and quarantine all work; characters the console cannot show become `?`. | scripted by hand |

## Scored ideas

Scores 1-5 (5 best; for risk 5 = safest). DONE means built and tested.

| # | Idea | User value | Differentiation | Effort (5 = cheap) | Risk | Status |
|---|---|---|---|---|---|---|
| 1 | Quarantine summary under xdist | 5 | 2 | 4 | 5 | DONE |
| 2 | Clear error for a damaged quarantine file | 4 | 1 | 5 | 5 | DONE |
| 3 | `flakebox doctor` (round 4 idea 18) | 3 | 2 | 4 | 5 | DONE |
| 4 | `git bisect` command for a regression (idea 20) | 3 | 3 | 5 | 5 | DONE |
| 5 | GitHub annotations output (idea 22, annotations half) | 3 | 2 | 4 | 4 | DONE (not run on a real runner) |
| 6 | Exact Wilson edges | 1 | 1 | 5 | 5 | DONE |
| 7 | Property tests for stats, detection, plugin | 4 | 1 | 4 | 5 | DONE |
| 8 | Upgrade test from a 0.4.5 database and export | 5 | 1 | 4 | 5 | DONE |
| 9 | Golden files for every output format | 4 | 1 | 4 | 5 | DONE |
| 10 | Mutation sanity script | 3 | 1 | 3 | 5 | DONE |
| 11 | `__author__` plus a pinning test | 2 | 1 | 5 | 5 | DONE |
| 12 | Competitor cell corrections (Trunk, Datadog) | 2 | 1 | 5 | 5 | DONE |
| 13 | Owner from CODEOWNERS (idea 21; Datadog documents it) | 3 | 3 | 3 | 4 | NOT-DONE |
| 14 | SARIF output | 2 | 2 | 3 | 4 | NOT-DONE (no code location to point at) |
| 15 | JSON Schema file for `--format json` (idea 23) | 3 | 2 | 4 | 5 | NOT-DONE (goldens pin the shape; no validator in stdlib) |
| 16 | Real pytest entry-point plugin (idea 17) | 4 | 4 | 2 | 2 | NOT-DONE |
| 17 | Faster `report` on huge histories (idea 12) | 4 | 2 | 2 | 3 | NOT-DONE (`prune` is the workaround) |
| 18 | Minutes of CI time lost to flakes (idea 19) | 4 | 3 | 3 | 4 | NOT-DONE (needs run durations; the cost line counts runs) |
| 19 | TRX / NUnit / Playwright JSON input (idea 24) | 4 | 3 | 2 | 4 | NOT-DONE |
| 20 | Multiple-testing guard when thousands of tests are scanned | 3 | 3 | 3 | 3 | NOT-DONE (benchmark shows 0% healthy tests called flaky; no change without data) |
| 21 | Post a PR comment from the Action | 3 | 1 | 3 | 2 | NOT-DONE (needs a token; network) |
| 22 | Release workflow with trusted publishing (idea 16) | 4 | 1 | 3 | 2 | NOT-DONE (needs Dan's PyPI settings) |
| 23 | `py.typed` plus a type checker in CI (idea 13) | 2 | 1 | 3 | 3 | NOT-DONE (mypy not installed here) |
| 24 | Shell completions (idea 26) | 1 | 1 | 4 | 5 | NOT-DONE |
| 25 | Real Windows / macOS run (idea 14) | 5 | 1 | 1 | 5 | NOT-DONE (cannot from here; CI will) |
| 26 | Slack/webhook notification (idea 25) | 2 | 1 | 3 | 2 | NOT-DONE (network, secrets) |
| 27 | Per-test duration trend (slow-test drift) | 3 | 2 | 3 | 4 | NOT-DONE |

## What could not be tested

- Windows, macOS and Python 3.10: nothing ran (3.13 only this round).
- `report --format github` was never run on a GitHub runner. The escaping
  follows the runner's documented command rules as I know them (`%`, CR,
  LF in data; also `:` and `,` in properties). GitHub also limits how many
  annotations a step shows; I did not look the exact limit up.
- pytest-xdist: pytest 8.x with xdist 3.x only, in a scratch environment.
  The system Python used for the main suite has no xdist, so the real-xdist
  test skips there; it passed in the scratch environment and in the clean
  venv used for the sdist run.
- The repository's visibility (public or private) could not be checked from
  here (GitHub access was refused). The README and package metadata link to
  `github.com/calasdan-sketch/flakebox`; if the repository is private those
  links and the `pip install git+https` line are wrong and should come out.
- Trunk's overview page and the Buildkite and flakewall pages were not
  re-read.
- Go and Maven runner tests ran in the full suite (they passed this time).

## Numbers

- Tests before: 356 passed, 2 skipped (round 4 notes, Python 3.13). After:
  404 passed, 3 skipped on 3.13 (the extra skip is the xdist test, because
  xdist is not installed in that interpreter). From the unpacked sdist, in a
  clean venv with a wheel-built install and xdist: 402 passed, 3 skipped,
  Go tests left out.
- Accuracy benchmark: `benchmarks/RESULTS.txt` unchanged, byte for byte
  (healthy tests called flaky 0.0%, real flakes found 97.0%, all floors
  met). Round 5 changes no detection rule.
- Speed: unchanged paths; a 200,000-testcase report records in 4.5 s.
- `ruff check`: clean. `twine check --strict`: passes for wheel and sdist.
