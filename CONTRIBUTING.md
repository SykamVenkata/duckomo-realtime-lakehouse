# Contributing

## Setup

Requirements: Git, Python 3.12, Docker Desktop.

```powershell
git clone https://github.com/SykamVenkata/duckomo-realtime-lakehouse.git
cd duckomo-realtime-lakehouse
.\tasks.ps1 install   # macOS or Linux: make install
```

`install` (alias `setup`) creates `.venv`, installs the dev tools and installs the pre-commit hooks, which then run on every commit.

## Workflow

1. Pick or create an issue.
2. Create a branch: `feat/<short-name>`, `fix/<short-name>`, `docs/<short-name>` or `chore/<short-name>`.
3. Commit with [Conventional Commits](https://www.conventionalcommits.org/): `feat: add low voltage alert`, `fix: dedupe on robot clock`.
4. Run `.\tasks.ps1 check` (lint and test; `make check` on macOS or Linux).
5. Open a pull request, fill in the template, wait for CI to pass, then squash and merge.

## Rules

* No direct commits to `main`.
* No secrets in code, config or notebooks. Use `.env` locally (git ignored) and Key Vault in Azure.
* Data contract changes are additive, or bump `envelope_version` (see `docs/DATA_CONTRACT.md`).
* Significant design changes get an ADR in `docs/adr/`.
