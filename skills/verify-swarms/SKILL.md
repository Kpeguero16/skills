---
name: verify-swarms
description: How to run swarms code offline and prove a change, red on the base and green on the branch, for kyegomez/swarms, swarms-framework-docs and the Swarms API. Use when you need to run swarms, prove a fix or a deletion, check someone's PR, or the user says "verify".
---

# Verify swarms

Proof for a swarms change is a check you ran in this session that fails on the base and passes on the branch. For a deletion it's the search that shows nothing uses the code, plus the module's tests giving the same results before and after. Reading the diff isn't proof.

`$T` below is `../swarms-tools/scripts/swarms.py`, next to this skill's folder. Use `py -3` for `python3` on Windows.

## Launch

swarms is a library, so launching means trees to run against and a pinned environment.

1. `python3 $T doctor`. Fix any `FAIL` first.
2. Make an empty run folder outside every clone, such as `run=$(python3 -c "import os, tempfile; print(os.path.realpath(tempfile.mkdtemp()))")`. It works on Windows too, with `python` and your shell's syntax.
3. Make the trees:
   - Someone's PR: `python3 $T checkout --run "$run" 3166` gives `wt-swarms-3166` at the PR head and `base-swarms-3166` at its merge base. Use `docs#400` for a docs PR.
   - Your own branch in a T3 worktree: that worktree is the head. `python3 $T checkout --run "$run" --no-base master` gives the base.
4. The venv in the swarms clone has master's dependencies. If the change edits `pyproject.toml` or the requirements, make a venv under `$run`, install into it, and pass its python with `--python`. Otherwise say the run used the old versions.
5. The venv is Python 3.14 and CI runs 3.10 to 3.12. Say so when the behavior could depend on the version.

## Doctor

`python3 $T run --tree <tree> -- python -c "import swarms"` prints `swarms from <path>`, and the path must be inside the tree. The main clone's venv has an editable install, so without the pinned `PYTHONPATH` every run tests the main clone instead. `run` and `prove` refuse to continue when this happens.

`run` also sets `SWARMS_TELEMETRY_ON=false` (a tree from before #3915 sends telemetry when it's unset), blanks every `*_API_KEY`, and turns off `.env` loading. Never import swarms any other way.

## Drive

- Tests: `python3 $T run --tree <tree> --log <file> -- pytest tests/<path> -q -p no:cacheprovider`.
- A repro script lives outside the tree, in `$run/scratch/`: `-- python $run/scratch/repro.py`.
- Red and green in one step:

  ```bash
  python3 $T prove --base <base tree> --head <head tree> --copy tests/<new test> \
    --evidence <dir> -- pytest tests/<new test> -q -p no:cacheprovider
  ```

  `--copy` puts the branch's new or changed test into the base tree for the base run, then puts the base tree back. `PROOF` means it failed on the base and passed on the head. `NOT PROVEN` means it didn't, and the PR isn't proven.
- A deletion: `python3 $T scan <name> --tree <base tree> --docs <docs tree>` lists every mention in swarms, tests, examples and the docs. Then run the module's tests on both trees and compare the pass and fail sets. They must match, and some tests already fail on master.
- Format and lint the changed files: `-- black --check <files>` and `-- ruff check <files>`. Both read their settings from the tree's `pyproject.toml`, so pass no style flags.
- Stay offline. Mock the model or use recorded responses. When only a live model call could prove something, say what's unproven. A live call needs my yes under the paid-run rule in `global/AGENTS.md`, and `run` can't make one, because it blanks the keys.

### Docs

- In the docs tree: `npx -y mint@4.2.970 validate` and `npx -y mint@4.2.970 broken-links`. `validate` sometimes fails with ENOENT on a `src/_props/...` file while another mint run is going; rerun it before calling it a failure.
- The proof is that the page matches the code. Read the source it documents in a swarms tree at `upstream/master`, and run the page's examples through `run` with the model mocked. A docs PR's red on the base is the old page's claims failing against the new code.

### CI on a PR

A failing job counts against a PR only when the same job passes on master. `python3 $T status` compares job names. To compare the tests inside a job, take the PR job's log and the same job's latest master run (`gh run list --repo kyegomez/swarms --workflow <name> --branch master`, then `gh api repos/kyegomez/swarms/actions/jobs/<id>/logs`), and diff the sorted FAILED and ERROR lines. When a job fails before any test runs (lint, build, install), compare the error itself.

## The API

The Swarms API (`The-Swarm-Corporation/Swarms-API`) is a FastAPI app, `api.api:app`. `$T` uses its profile when a remote of the tree names that repo, and `--target api` sets it from anywhere else. Its proof is the unit tests on both trees, a `TestClient` repro and the OpenAPI hash. CI proves nothing there, because the profile's `ci` is `none`.

- Trees: `python3 $T checkout --target api --run "$run" 1181` gives `wt-swarms-api-1181` and `base-swarms-api-1181`. For a merged PR the base is the base branch as it was before the merge commit. For your own branch, the T3 worktree is the head, and `python3 $T checkout --target api --run "$run" --no-base $(git merge-base HEAD upstream/main)`, run in that worktree, gives the base it started from.
- `run` and `prove` use the venv in the API clone. In an API tree they check that `api` is found inside the tree without importing it, and blank every variable with a `KEY`, `KEYS`, `TOKEN`, `SECRET`, `PASSWORD` or `DSN` part in its name, such as `SUPABASE_KEY` and `SENTRY_DSN`. They refuse to start when a `.env` exists in the tree's `api/`, in the tree or in any folder above it, since the `api/` modules call `load_dotenv()` and that search walks up. Never read a `.env`, and never copy one into a tree. Starting the server with real keys belongs to the smoke test, which isn't built yet, so no proof run starts it.
- Kye's guides run the tests with `uv run --frozen`, on the versions in `uv.lock`. `run` and `prove` print a `WARN` when the venv has others. Then sync it from a tree at `upstream/main`, while nothing else is using it:

  ```bash
  UV_PROJECT_ENVIRONMENT=<API clone>/.venv python3 $T run --tree <main tree> -- uv sync --frozen --inexact
  ```

  Keep `--inexact`. Without it, uv removes packages `uv.lock` doesn't have, such as `tzdata`, which some tests need on Windows. A tree from before the last `uv.lock` change still warns after the sync, which is fine.
- For a PR that changes `uv.lock`, make a venv of its own: run the same command with the variable at `$run/venv` and the tree at the PR's, then pass that venv's python with `--python`.
- On Windows `uv run --frozen` can't load `tests/unit`, because the API calls `os.register_at_fork`, which Windows lacks. The clone's venv has a stand-in for it, so use that venv and say so in the PR's Checks section. A venv in `$run` needs both additions: copy `swarms_api_windows_compat.py` and `.pth` from the clone venv's `Lib/site-packages` into its own, then run `uv pip install --python <its python> tzdata`.
- Unit tests: prove the new or changed test with `python3 $T prove --base <base> --head <head> --copy tests/unit/<test> --evidence <dir> -- pytest tests/unit/<test> -q -p no:cacheprovider`. Then run all of `tests/unit` on both trees and compare the pass and fail sets. Leave `tests/live` and `tests/performance` alone, since both need a running server and real keys.
- A `TestClient` repro goes in `$run/scratch/repro.py`. It sets dummy `SUPABASE_URL` and `SUPABASE_KEY` before importing `api.api`, patches `api.database_ops.supabase_client` and the lookups the route makes, sends the request through `TestClient(app, raise_server_exceptions=False)` and asserts the status and body. Run it with `prove ... -- python $run/scratch/repro.py`. The auth middleware answers a bad key before any route runs, so a bug behind auth needs the key lookup stubbed to return a user, or the endpoint function called directly, as the unit tests do.
- The OpenAPI hash, on both trees:

  ```bash
  python3 $T run --tree <tree> -- python -c "import hashlib, json; from api.api import app; \
  print(hashlib.sha256(json.dumps(app.openapi(), sort_keys=True).encode()).hexdigest()[:16])"
  ```

  The docs' API reference pages come from `openapi.json`. The same hash on both trees means they don't change. A different hash means the PR body's docs section names the pages.
- Format and lint the changed files with `-- black --check <files>` and `-- ruff check <files>`, as for the framework.

## Evidence

For each claim, keep the command, the tree it ran in, the `swarms from` line and the result. `--log` and `--evidence` save all four. Keep a PR's evidence in its task folder, `tasks/<slug>/evidence/`, so cleanup can't delete it. Report numbers ("tests/tools: 177 passed, 4 failed, the same tests as on master"), never "tests pass".

## Cleanup

`python3 $T cleanup --run "$run"` removes every worktree under the run folder, then the folder. Run it after a failure too, and check that it printed no `still listed` line. It never touches other worktrees, stale ones included, because other sessions own them.
