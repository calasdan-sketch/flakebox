# Publish checklist for flakebox (for Dan)

Nothing here has been run for you. Every command below is yours to run.

**Version to release: 0.6.0.** PyPI has 0.4.5 and 0.4.4 only, so 0.5.0 was
never published; 0.6.0 contains both. It is a minor release in 0.x with
visible behaviour changes (stricter "flaky" calls, new commands). Nobody's
scripts break on the command line, but reports will list fewer flaky
tests than 0.4.5 did.

## Before you publish

0. Open https://github.com/calasdan-sketch/flakebox in a private browser
   window. If it says "404", the repository is private: then the links in
   `pyproject.toml` (the three `[project.urls]` lines) and the
   `pip install git+https://...` lines in `README.md` do not work for
   strangers. Remove them before publishing (or make the repository
   public). Nobody could check this from the build machine.
1. On GitHub, merge the `expert-2` branch into `main` and wait for the
   `ci` workflow. It runs on Windows and macOS for the first time; if
   anything is red there, do not publish.
2. Look at `CHANGELOG.md`: the top heading says "0.6.0 (unreleased)". Change
   it to "0.6.0" with the date.
3. In `README.md`, remove the "Which version do you get?" note at the top of
   the quick start and the "once 0.6.0 is on PyPI" lines in "Install", and
   delete the `git+https` install line.
4. Run the tests one last time: `python -m pytest -q` (about 2 minutes).
   The author line must read "Calas Automations Inc." (a test checks it).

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

Tell anyone who already uses the generated pytest plugin to regenerate it
(`flakebox quarantine --format pytest`): the plugin is a copy of a file, so
the quarantine fixes in 0.6.0 only arrive when it is regenerated.


Run `pip install --upgrade flakebox` in a clean environment and the
README quick start once.
