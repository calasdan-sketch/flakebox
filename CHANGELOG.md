# Changelog

## 0.5.1 - 2026-11-27

- `--db` pointing into a folder that does not exist is now a clean `error: cannot use database ...: folder ... does not exist` (exit 2) and creates nothing. Before, it silently created the whole folder chain, so a typo such as `/nonexistent/dir/x.db` made directories elsewhere on the disk. The default `~/.flakebox/` folder is still created on first use.
- Lint config added (`[tool.ruff]`).

## 0.5.0 - 2026-11-27

Added (all additive; defaults reproduce 0.4.x verdicts):

- Flake evidence on every flaky/`history` entry: `flips`,
  `same_commit_flip`, `evidence` (weak / likely / confirmed) and
  `pattern` (intermittent / regression / fixed) in the JSON.
- 95% Wilson range of the failure rate (`rate_low`, `rate_high`) in the
  JSON, the report table and `history`.
- `--min-evidence {weak,likely,confirmed}` on `report`, `quarantine` and
  `history`, and a `min-evidence` input on the GitHub Action. Tests below
  the bar are listed under `below_evidence` (JSON) / "Not enough
  evidence" (markdown) and are not quarantined.
- Maven surefire `<flakyFailure>` / `<flakyError>` children are recorded as
  failures alongside the final pass (same-run retry evidence).
- `first_failing_commit` for regression-looking tests.
- `store.test_history()` entries gain a `run` key.

Changed:

- The markdown flaky table has two more columns (95% range, evidence).
  Scripts should read `report --format json` (fields only added).

No schema or export-format change; no migration needed.

Also: the test suite now passes on pytest 9 (one test expected the older import-error wording).
