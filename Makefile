# Duckomo task runner for macOS and Linux (Windows: use .\tasks.ps1)
# One command setup from a clean clone: make install
.PHONY: help install setup lint format test check sim uat twin robot-check servo-health fabric-notebook up inspect logs down clean

PYTHON ?= python3
VENV := .venv
PY := $(VENV)/bin/python

# Simulator defaults for `make sim`; override like: make sim SIM_COUNT=600 SIM_SEED=7 SIM_SCENARIO=fall
SIM_COUNT ?= 50
SIM_SEED ?= 42
SIM_FAULT_RATE ?= 0.002
SIM_SCENARIO ?= mixed

# UAT run settings for `make uat`; the uat workflow defaults to 36000 frames with Spark on.
# UAT_SPARK=true needs Java and: .venv/bin/pip install -r qa/requirements-uat.txt
UAT_FRAMES ?= 6000
UAT_SEED ?= 2026
UAT_FAULT_RATE ?= 0.01
UAT_SPARK ?= false

help:
	@echo "install  create .venv, install dev tools and pre-commit hooks (setup is an alias)"
	@echo "lint     run every pre-commit check on all files"
	@echo "format   apply ruff fixes and formatting"
	@echo "test     run unit and contract tests"
	@echo "check    lint and test, the same gate QA runs on pull requests"
	@echo "sim      short seeded simulator run through the edge publisher, envelopes on stdout"
	@echo "uat      the uat workflow run locally: seeded faulty session to Bronze plus report in uat-report/"
	@echo "twin     replay a twin rollout through the edge publisher: make twin ROLLOUT=rollout.jsonl"
	@echo "robot-check  capture a minute of robotctl monitor --json over SSH and run the preflight: make robot-check ROBOT=user@ip"
	@echo "servo-health  daily batch: silver servo readings to gold.servo_health_daily (DAYS=3 by default)"
	@echo "fabric-notebook  rebuild fabric/notebooks/nb_duckomo_medallion.ipynb from streaming/"
	@echo "up       start the local Docker stack"
	@echo "inspect  print row counts and samples from the lake"
	@echo "logs     follow Spark logs"
	@echo "down     stop the local stack (data is kept)"
	@echo "clean    stop the stack and delete local lake data"

install:
	test -d $(VENV) || $(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements-dev.txt
	$(PY) -m pre_commit install

setup: install

lint:
	$(PY) -m pre_commit run --all-files

format:
	$(PY) -m ruff check --fix .
	$(PY) -m ruff format .

test:
	$(PY) -m pytest

check: lint test

sim:
	$(PY) simulator/duck_simulator.py --seed $(SIM_SEED) --count $(SIM_COUNT) --fault-rate $(SIM_FAULT_RATE) --scenario $(SIM_SCENARIO) --no-realtime \
		| $(PY) edge/edge_publisher.py --sink stdout --source duck_simulator

uat:
	FRAMES=$(UAT_FRAMES) SEED=$(UAT_SEED) FAULT_RATE=$(UAT_FAULT_RATE) SPARK=$(UAT_SPARK) PYTHON=$(PY) bash scripts/uat.sh

# Capture CAPTURE_S seconds from the real robot over SSH and check it (docs/ROBOT_DAY_ONE.md, step 2).
CAPTURE_S ?= 60
robot-check:
	@test -n "$(ROBOT)" || (echo "usage: make robot-check ROBOT=user@robot-ip" && exit 2)
	mkdir -p data/robot
	ssh "$(ROBOT)" 'timeout $(CAPTURE_S) robotctl monitor --json' > data/robot/first_contact.jsonl || true
	$(PY) qa/robot_preflight.py data/robot/first_contact.jsonl --report data/robot/first_contact_report.md

twin:
	@test -n "$(ROLLOUT)" || (echo "usage: make twin ROLLOUT=path/to/rollout.jsonl" && exit 2)
	$(PY) twin/twin_publisher.py "$(ROLLOUT)" --no-realtime \
		| $(PY) edge/edge_publisher.py --sink stdout --source duck_twin --event-time robot

servo-health:
	docker compose run --rm servo-health

fabric-notebook:
	$(PY) scripts/build_fabric_notebook.py

up:
	docker compose up -d --build

inspect:
	docker compose run --rm inspect

logs:
	docker compose logs -f spark

down:
	docker compose down

clean: down
	rm -rf data
