<#
.SYNOPSIS
    Duckomo task runner for Windows. Usage: .\tasks.ps1 <task>
.DESCRIPTION
    install  create .venv, install dev tools, install pre-commit hooks (setup is an alias)
    lint     run all pre-commit checks on every file
    format   apply ruff fixes and formatting
    test     run unit and contract tests
    check    lint and test, the same gate QA runs on pull requests
    sim      short seeded simulator run through the edge publisher, envelopes on stdout
    uat      the uat workflow run locally (needs Git Bash): seeded faulty session to Bronze plus report
    up       start the local stack
    inspect  print row counts and samples from the lake
    servo-health  daily batch: silver servo readings to gold.servo_health_daily
    fabric-notebook  rebuild fabric\notebooks\nb_duckomo_medallion.ipynb from streaming\
    logs     follow Spark logs
    down     stop the local stack (data is kept)
    clean    stop the stack and delete local lake data
#>
param([Parameter(Position = 0)][string]$Task = "help")
$ErrorActionPreference = "Stop"
$venvPython = ".\.venv\Scripts\python.exe"

switch ($Task) {
    { $_ -in "install", "setup" } {
        if (!(Test-Path .venv)) { python -m venv .venv }
        & $venvPython -m pip install --upgrade pip
        & $venvPython -m pip install -r requirements-dev.txt
        & $venvPython -m pre_commit install
        Write-Host "Setup complete. Activate with: .\.venv\Scripts\Activate.ps1"
    }
    "lint"    { & $venvPython -m pre_commit run --all-files }
    "format"  {
        & $venvPython -m ruff check --fix .
        & $venvPython -m ruff format .
    }
    "test"    { & $venvPython -m pytest }
    "check"   {
        & $venvPython -m pre_commit run --all-files
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $venvPython -m pytest
    }
    "sim"     {
        & $venvPython simulator\duck_simulator.py --seed 42 --count 50 --no-realtime |
            & $venvPython edge\edge_publisher.py --sink stdout --source duck_simulator
    }
    "uat"     {
        $env:FRAMES = "6000"; $env:SEED = "2026"; $env:FAULT_RATE = "0.01"; $env:SPARK = "false"
        $env:PYTHON = ".venv/Scripts/python.exe"  # forward slashes, bash runs the script
        bash scripts/uat.sh
    }
    "up"      { docker compose up -d --build }
    "inspect" { docker compose run --rm inspect }
    "servo-health" { docker compose run --rm servo-health }
    "fabric-notebook" { & $venvPython scripts\build_fabric_notebook.py }
    "logs"    { docker compose logs -f spark }
    "down"    { docker compose down }
    "clean"   {
        docker compose down
        if (Test-Path data) { Remove-Item -Recurse -Force data }
        Write-Host "Local lake data removed."
    }
    default   { Get-Help $PSCommandPath -Detailed }
}
