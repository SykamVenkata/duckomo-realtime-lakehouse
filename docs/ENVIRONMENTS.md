# Environments

Duckomo™ moves code through four environments. Each one answers a different question, and each has a clear owner and exit gate.

| Environment | Where it runs | Question it answers | Gate to move on |
|---|---|---|---|
| dev | feature branches and the local simulator on a laptop | does my change work on my machine? | `make check` (or `.\tasks.ps1 check`) passes, pull request opened |
| QA | automated checks on every pull request | does the change keep the contract and the tests green? | every QA check is green |
| UAT | a staging run of the full simulator to Bronze path, started by hand | does a long, faulty session still land correctly in Bronze? | Narendra signs off with [UAT_CHECKLIST.md](UAT_CHECKLIST.md) |
| prod | `main` plus a release tag | what is released and promoted to the Fabric prod workspace? | Narendra creates the tag, publishes the draft release and promotes the Fabric workspace |

## dev

* Work happens on a short lived branch from `main` (naming rules are in [CONTRIBUTING.md](../CONTRIBUTING.md)).
* One command setup from a clean clone: `make install` on macOS or Linux, `.\tasks.ps1 install` on Windows. This creates `.venv`, installs the pinned dev tools from `requirements-dev.txt` and installs the pre commit hooks (ruff, ruff format, gitleaks and the file hygiene checks).
* Everyday targets: `lint`, `format`, `test`, `check` (lint and test together) and `sim`.
* `sim` is a short seeded simulator run piped through the edge publisher with the stdout sink, so you can see real envelopes without Docker or a broker. Change its size with `make sim SIM_COUNT=600 SIM_SEED=7`.
* The full local stack (Mosquitto, bridge, Kafka, Spark, Delta) still starts with `up` and is checked with `inspect`.
* Local settings come from `.env`, copied from [.env.example](../.env.example). The example holds placeholder names only; real connection strings never enter the repo.
* The Fabric dev workspace is the cloud sandbox for this stage. Pointing the edge publisher at it is a `.env` change only.

## QA

* Runs automatically on every pull request in GitHub Actions: [.github/workflows/qa.yml](../.github/workflows/qa.yml).
* Jobs:
  * Lint: every pre commit hook (ruff, ruff format, gitleaks, file hygiene).
  * Unit tests with coverage: `pytest --cov`, gated by `fail_under` in `pyproject.toml`; `coverage.xml` is uploaded as an artifact.
  * Simulator smoke run: a clean seeded run must match [DATA_CONTRACT.md](DATA_CONTRACT.md) with zero issues, and a faulty seeded run piped through the edge publisher must flag the injected faults with zero contract violations. Both reports are uploaded as artifacts.
  * Spark tests: `tests/test_normalize_spark.py` runs `streaming/normalize.py` in local Spark, in batch and as a stream, so a change that stalls Gold windows fails here.
  * Monitor format: `tests/test_monitor_format.py` runs the simulator as a real process and checks that every line keeps the `robotctl monitor --json` format.
  * QA passed: one summary check that is green only when every job above is green. This is the check to require on `main`.
* The validator is [qa/frame_contract.py](../qa/frame_contract.py). It sorts every problem into a quality issue (a fault the contract expects and the pipeline flags) or a contract violation (the producer broke the shape). `tests/test_frame_contract.py` fails if the validator and the contract document drift apart.
* Run the same checks locally with `make check` and `make sim`, or with the commands in the workflow file.
* Nothing is deployed and no secrets are needed, so QA also runs safely on pull requests from forks.
* The CI workflow (`ci.yml`) adds the Docker end to end smoke test on pull requests, and reruns lint and tests on `main` after every merge. It does not repeat lint and tests on pull requests.

## UAT

* A manually started workflow (`workflow_dispatch`) named `uat`: [.github/workflows/uat.yml](../.github/workflows/uat.yml). Start it from the Actions tab with Run workflow.
* Inputs: frames (default 36000, one hour at 10 Hz), seed (default 2026), fault rate (default 0.01) and whether to run the Spark step (default on).
* What it does, all in [scripts/uat.sh](../scripts/uat.sh):
  1. Runs a seeded simulator session with faults on and pipes every line through the edge publisher (stdout sink, `--event-time robot` so an hour of frames keeps an hour of capture times), which writes the same envelopes Bronze stores.
  2. Validates the Bronze envelopes with [qa/frame_contract.py](../qa/frame_contract.py).
  3. Runs the unchanged `streaming/normalize.py` over those Bronze rows in a local batch Spark session ([qa/bronze_to_silver_check.py](../qa/bronze_to_silver_check.py)), so the real Silver code path, quality flags and natural key dedupe are exercised.
  4. Builds `gold.walk_sessions` from that Silver data with the streaming job's own function.
  5. Writes a short report with [qa/uat_report.py](../qa/uat_report.py): frames, faults detected, contract violations and the Silver counts, with pass or fail gates. It is shown on the run summary page and uploaded as the `uat-report-<run number>` artifact.
* `make uat` runs the same script locally (6000 frames, Spark off by default).
* Narendra reads the report and signs off using [UAT_CHECKLIST.md](UAT_CHECKLIST.md) before a release.
* The Fabric test workspace is the cloud counterpart: promote dev to test in the Fabric deployment pipeline when UAT is signed off.

## prod

* prod is `main` plus a version tag (`v0.2.0` and so on). Only Narendra creates tags.
* Pushing a tag starts the release workflow, [.github/workflows/release.yml](../.github/workflows/release.yml):
  1. Verify: the tagged commit must be on `main`, the tests must pass on it, and release notes are built from [CHANGELOG.md](../CHANGELOG.md) by [scripts/release_notes.py](../scripts/release_notes.py). If the changelog has no section for the version yet, the notes fall back to Unreleased with a warning at the top.
  2. Draft: runs in the `prod` environment (so it waits for Narendra's approval once that environment has a required reviewer) and creates a draft GitHub release. A tag with a hyphen, such as `v0.2.0-rc.1`, becomes a draft prerelease.
* Nothing is published or deployed automatically. Narendra publishes the draft release and promotes the Fabric test workspace to prod in the Fabric deployment pipeline himself.

### Releasing, step by step

1. In a pull request, move the Unreleased entries in CHANGELOG.md under a new `## [0.2.0] - <date>` heading and merge it once `QA passed` is green.
2. Run `uat` on that `main` commit and sign off with [UAT_CHECKLIST.md](UAT_CHECKLIST.md).
3. Tag that commit and push the tag:
   ```bash
   git checkout main && git pull
   git tag -a v0.2.0 -m "Duckomo v0.2.0"
   git push origin v0.2.0
   ```
4. Approve the `prod` deployment on the workflow run, then review the draft on the Releases page and publish it.
5. Promote the Fabric workspace from test to prod in the deployment pipeline.

## Repo settings to switch on

These settings live in GitHub, not in the repo, so they are changed by hand by the repo owner. Workflows in this repo never change them.

| Setting | Where | What to set | Why |
|---|---|---|---|
| Protect `main` | Settings, Rules, Rulesets, New branch ruleset, target `main` (or Settings, Branches, Add rule) | Require a pull request before merging (0 approvals, since a solo maintainer cannot approve their own pull request); require status checks to pass, add `QA passed`; block force pushes; restrict deletions | nothing reaches prod without a green QA run |
| Required QA check | same ruleset | status check `QA passed` (from the QA workflow), optionally also `End to end smoke test` | one stable check name, so QA jobs can change without touching settings |
| prod environment | Settings, Environments, New environment `prod` | Required reviewers: SykamVenkata; leave "Prevent self review" off; Deployment branches and tags: Selected, add tag rule `v*` | the draft release job waits for an explicit approval and only runs for version tags. Create it before the first tag, otherwise GitHub creates `prod` with no protection on first use |
| Protect version tags | Settings, Rules, Rulesets, New tag ruleset, target `v*` | Restrict creations, updates and deletions to the repo admin | only Narendra can cut or move a release |
| Default workflow token | Settings, Actions, General, Workflow permissions | Read repository contents permission; leave "Allow GitHub Actions to create and approve pull requests" off | every workflow already asks for the least access it needs; the release job alone asks for `contents: write` |
| Delete merged branches | Settings, General, Pull Requests | Automatically delete head branches | stacked pull requests retarget to `main` on their own after the lower one merges |
