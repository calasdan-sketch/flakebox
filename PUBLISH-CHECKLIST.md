# Publish checklist for flakebox (for Dan)

Nothing here has been run for you. Every command below is yours to run.

**Version to release: 0.6.0.** PyPI has 0.4.5 and 0.4.4 only, so 0.5.0 was
never published; 0.6.0 contains both. It is a minor release in 0.x with
visible behaviour changes (stricter "flaky" calls, new commands). Nobody's
scripts break on the command line, but reports will list fewer flaky
tests than 0.4.5 did.

## Before you publish

1. On GitHub, merge the `expert-2` branch into `main` and wait for the
   `ci` workflow. It runs on Windows and macOS for the first time; if
   anything is red there, do not publish.
2. Look at `CHANGELOG.md`: the top heading says "0.6.0 (unreleased)". Change
   it to "0.6.0" with the date.
3. In `README.md`, remove the "Which version do you get?" note at the top of
   the quick start and the "once 0.6.0 is on PyPI" lines in "Install", and
   delete the `git+https` install line.
4. Run the tests one last time: `python -m pytest -q`.

## Build and check (nothing is uploaded)

```
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

Open a new terminal, make a new virtual environment, run
`pip install dist/flakebox-0.6.0-py3-none-any.whl`, then `flakebox --version`
(must say 0.6.0).

## Publish (your PyPI account; this is the step that cannot be undone)

```
python -m twine upload dist/*
```

A version number can never be reused on PyPI, so be sure of step 1-4 first.
Then tag: `git tag v0.6.0` and `git push origin v0.6.0`.

## After

Run `pip install --upgrade flakebox` in a clean environment and the
README quick start once.
