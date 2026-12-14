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
  * Monitor format: `tests/test_monitor_format.py` runs the simulator as a real process and checks that every line keeps the `robotctl monitor --json` format.
  * QA passed: one summary check that is green only when every job above is green. This is the check to require on `main`.
* The validator is [qa/frame_contract.py](../qa/frame_contract.py). It sorts every problem into a quality issue (a fault the contract expects and the pipeline flags) or a contract violation (the producer broke the shape). `tests/test_frame_contract.py` fails if the validator and the contract document drift apart.
* Run the same checks locally with `make check` and `make sim`, or with the commands in the workflow file.
* Nothing is deployed and no secrets are needed, so QA also runs safely on pull requests from forks.

## UAT

* A manually started workflow (`workflow_dispatch`) named `uat`.
* Runs a longer seeded simulator session with faults on, passes every line through the edge publisher to build Bronze envelopes locally on the runner, and uploads a short report (frames, faults detected, contract violations) as a workflow artifact.
* Narendra reads the report and signs off using [UAT_CHECKLIST.md](UAT_CHECKLIST.md) before a release.
* The Fabric test workspace is the cloud counterpart: promote dev to test in the Fabric deployment pipeline when UAT is signed off.

## prod

* prod is `main` plus a version tag (`v0.2.0` and so on). Only Narendra creates tags.
* Pushing a tag starts the release workflow, which builds release notes from [CHANGELOG.md](../CHANGELOG.md) and creates a draft GitHub release. Nothing is published or deployed automatically.
* Narendra publishes the draft release and promotes the Fabric test workspace to prod in the Fabric deployment pipeline himself.
