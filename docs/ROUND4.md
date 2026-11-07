# Round 4: the first hour of someone who types `pip install`

Scope: what a stranger gets from the built package, not what the repo
contains. Version stays 0.6.0 (still unreleased).

## How this was reviewed (honest)

No sub-agents could be spawned in this session, so one reviewer played
every role below. Each "finding" lists the command that produced it; none
is an opinion without a run. Nothing was run on Windows or macOS.

## Panel findings

| Role | Finding | Proof |
|---|---|---|
| Stranger with only the README | The quick start works from the wheel (3 commands, output matches the README table), in a folder with spaces. But `pip install flakebox` gets 0.4.5, because 0.6.0 is unpublished; the old README line would silently give older behaviour. | Built wheel, fresh venv, README block extracted and run; `pip index versions flakebox` -> 0.4.5, 0.4.4 |
| Release engineer | The sdist cannot pass its own tests: `benchmarks/` and `CHANGELOG.md` are missing, so `TestBenchmarkFloors` fails with `ModuleNotFoundError`; the CI "sdist tests" step would fail. | `tar xzf` the sdist, `python -m unittest tests.test_expert2.TestBenchmarkFloors` |
| Release engineer | No author, no changelog URL, no development-status or pytest classifier; no `flakebox.__version__`. `twine check --strict` passes before and after. | `unzip -p *.whl '*/METADATA'` |
| Release engineer | Wheel contents are clean: no tests, no secrets, no personal paths; LICENSE, entry point present; no `py.typed` (deliberate, see ideas). | `unzip -l`, `grep` for paths |
| Hostile-input fuzzer | 1,500 mutated reports (control bytes, bad entities, surrogates, bidi) through `record`, `triage`, `report`: zero crashes. UTF-16, ISO-8859-1 and BOM reports are read. Bidi/ESC characters in names come out escaped. | seeded in-process fuzz loop; `cat -A` of the report |
| Hostile-input fuzzer | No size limit: a multi-GB "report" would be read whole into memory. | code read (`junit.read`) |
| Ops / read-only filesystem | A home folder that cannot be created was a **Python traceback** (`PermissionError`). | run as an unprivileged user with `HOME` on a read-only folder |
| Ops / read-only filesystem | `report` on a database file you cannot write fails with "attempt to write a readonly database", although it only reads; a WAL database in a read-only folder fails even a read-only open. | same, then `sqlite3` read-only open |
| CI integrator | Data piped from a runner could not be recorded (`--junit -` was "no such file"). `quarantine -o` and `export --out` wrote in place: a reader could see half a JSON file. | run; code read |
| Performance engineer | 3,000 tests x 120 runs (360,000 results, 29 MB): record 0.6 s per report, `report` 8-9 s, `history` 0.5 s. One window query is about 2/3 of the report time; an extra covering index only saves about 1 s. | `perf.py` timing; `cProfile`; index experiments |
| Concurrency | 8 parallel `record` calls into one new database all exit 0, no lock errors. | shell loop |
| Competitor's maintainer | Re-read Datadog's Flaky Test Management page (2026-11-07): states Quarantined / Disabled / Fixed, Jira work items, tests tagged with code owners. The README's "owner" cell for Datadog was "—"; corrected to say owner tags exist, expiry not described. Trunk's overview page is a script-rendered shell: only section headings were readable (track, investigate, quarantine, manage tickets), so those cells stay as they were and are unverified today. | `curl --compressed` and text search |
| Windows reviewer (static only) | No `shell=True`, no signals, no POSIX-only calls in the package. Text files are opened as UTF-8. New atomic writer uses `os.replace`, which fails on Windows if another program holds the target open: it is a clean `error:` line, the old file is untouched. Quarantine/export files are now LF on every OS (they were CRLF on Windows). `os.access(W_OK)` on Windows only sees the read-only attribute, which is what is wanted. One README sentence said "Runs on Windows 11" and a code comment said "measured on Windows 11"; nobody in this review could reproduce that, so both now say "designed for / reported". | code read, `grep` |

## Scored ideas

Scores 1-5 (5 best; for risk 5 = safest). DONE means built and tested in
this round.

| # | Idea | User value | Differentiation | Effort (5 = cheap) | Risk | Status |
|---|---|---|---|---|---|---|
| 1 | Report from standard input (`--junit -`) | 4 | 2 | 5 | 5 | DONE |
| 2 | Read commands work on a read-only database (incl. WAL copy) | 4 | 3 | 4 | 4 | DONE |
| 3 | OS errors are one line, exit 2; Ctrl-C exit 130 | 5 | 1 | 5 | 4 | DONE |
| 4 | Atomic writes for quarantine files and export | 4 | 2 | 4 | 4 | DONE |
| 5 | `flakebox.__version__`, one source | 2 | 1 | 5 | 5 | DONE |
| 6 | sdist ships `benchmarks/` and CHANGELOG | 4 | 1 | 5 | 5 | DONE |
| 7 | Metadata: author, changelog URL, classifiers | 3 | 1 | 5 | 5 | DONE |
| 8 | Refuse reports over 512 MB | 3 | 1 | 5 | 5 | DONE |
| 9 | README tells the truth about the PyPI version | 5 | 1 | 5 | 5 | DONE |
| 10 | LF line ends for generated files on Windows | 2 | 1 | 5 | 5 | DONE |
| 11 | Datadog owner cell corrected from a re-read page | 2 | 1 | 5 | 5 | DONE |
| 12 | Faster `report` on big histories (rewrite the window query) | 4 | 2 | 2 | 3 | NOT-DONE (measured; `prune` is the workaround) |
| 13 | `py.typed` plus a type checker in CI | 2 | 1 | 3 | 3 | NOT-DONE (would claim something unchecked) |
| 14 | A real Windows and macOS run | 5 | 1 | 1 | 5 | NOT-DONE (cannot from here; CI will) |
| 15 | Python 3.14 classifier (CI matrix already has it) | 1 | 1 | 5 | 4 | NOT-DONE (unverified here) |
| 16 | Release workflow with PyPI trusted publishing | 4 | 1 | 3 | 2 | NOT-DONE (needs Dan's PyPI settings; never publish) |
| 17 | Real pytest plugin entry point instead of generated file | 4 | 4 | 2 | 2 | NOT-DONE (changes how every pytest run loads) |
| 18 | `flakebox doctor` (db path, writable, version, pytest found) | 3 | 2 | 3 | 5 | NOT-DONE |
| 19 | Minutes of CI time lost to flakes | 4 | 3 | 3 | 4 | NOT-DONE |
| 20 | Print a `git bisect` command for a regressed test | 3 | 3 | 4 | 5 | NOT-DONE |
| 21 | Owner from CODEOWNERS | 3 | 3 | 3 | 4 | NOT-DONE |
| 22 | GitHub annotations / SARIF output | 3 | 2 | 3 | 4 | NOT-DONE |
| 23 | JSON schema for `--format json` | 3 | 2 | 4 | 5 | NOT-DONE |
| 24 | Other report formats (TRX, NUnit, Playwright JSON) | 4 | 3 | 2 | 4 | NOT-DONE |
| 25 | Webhook/Slack notification | 2 | 1 | 3 | 2 | NOT-DONE (network, needs secrets) |
| 26 | Shell completions | 1 | 1 | 4 | 5 | NOT-DONE |

## What could not be tested

- Windows and macOS: nothing ran. Python 3.10: not installed here
  (3.11, 3.12, 3.13 ran the whole suite, Linux only).
- Trunk and Buildkite claims: pages not readable here; cells unchanged.
- The Go and Maven runner tests: the Go test builds the standard library on
  first use and timed out under this sandbox's load once, then passed in
  55 s; it was left out of the repeat runs on 3.11 and 3.12.
- Running as an unprivileged user was done by hand (the test suite runs as
  root here, so one read-only test skips itself).
- The registry: only read (`pip index versions`, the PyPI JSON page).
  Nothing was uploaded.

## Numbers

- Tests before: 337 passed, 1 skipped (Python 3.13). After: 356 passed, 2
  skipped on 3.13 (the extra skip is the read-only test that cannot run as
  root); 355 and 354 passed on 3.11 and 3.12 (Go test left out); 354 passed
  when the suite was run from the unpacked sdist against the installed wheel.
- Accuracy benchmark: `benchmarks/RESULTS.txt` unchanged, byte for byte;
  round 4 touches no detection code.
- `ruff check`: clean. `twine check --strict`: passes for wheel and sdist.
