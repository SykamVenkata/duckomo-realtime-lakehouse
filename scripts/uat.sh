#!/usr/bin/env bash
# UAT run: seeded simulator session with faults -> edge publisher -> Bronze envelopes ->
# contract validator -> (optional) streaming normalizer in batch Spark -> report.
# Used by the uat workflow and by `make uat`, so a local run is the same as the CI run.
# Frames are generated faster than real time, so the edge publisher stamps captured_at from the
# robot clock (--event-time robot) to keep an hour of frames an hour apart for Gold windows.
#
# Settings (environment variables):
#   FRAMES=36000  SEED=2026  FAULT_RATE=0.01  HZ=10  SPARK=true|false  PYTHON=python
#   WORK=uat  REPORT_DIR=uat-report
set -euo pipefail

FRAMES="${FRAMES:-36000}"
SEED="${SEED:-2026}"
FAULT_RATE="${FAULT_RATE:-0.01}"
HZ="${HZ:-10}"
SPARK="${SPARK:-false}"
PYTHON="${PYTHON:-python}"
WORK="${WORK:-uat}"
REPORT_DIR="${REPORT_DIR:-uat-report}"

mkdir -p "$WORK"

echo "::group::Simulate ${FRAMES} frames (seed ${SEED}, fault rate ${FAULT_RATE}) and land Bronze"
"$PYTHON" simulator/duck_simulator.py --seed "$SEED" --count "$FRAMES" --hz "$HZ" \
  --fault-rate "$FAULT_RATE" --no-realtime \
  | "$PYTHON" edge/edge_publisher.py --sink stdout --source duck_simulator --event-time robot > "$WORK/bronze.jsonl"
wc -l "$WORK/bronze.jsonl"
head -n 200 "$WORK/bronze.jsonl" > "$WORK/bronze-sample.jsonl"
echo "::endgroup::"

echo "::group::Validate Bronze against the data contract"
# The report is the gate, so the validator only records its summary here.
"$PYTHON" qa/frame_contract.py "$WORK/bronze.jsonl" --envelopes --max-violations "$FRAMES" \
  --report "$WORK/contract.json" > /dev/null
echo "::endgroup::"

report_args=()
if [[ "$SPARK" == "true" ]]; then
  echo "::group::Normalize Bronze to Silver with streaming/normalize.py"
  rm -f "$WORK/silver.json"
  # A Spark failure is reported by the "Spark Silver check ran" gate below.
  "$PYTHON" qa/bronze_to_silver_check.py "$WORK/bronze.jsonl" --out "$WORK/silver.json" \
    || echo "Spark step failed, see the log above"
  echo "::endgroup::"
  report_args=(--silver "$WORK/silver.json" --require-silver)
fi

echo "::group::Write the UAT report"
set +e
"$PYTHON" qa/uat_report.py --contract "$WORK/contract.json" "${report_args[@]}" \
  --frames "$FRAMES" --seed "$SEED" --fault-rate "$FAULT_RATE" --hz "$HZ" --out-dir "$REPORT_DIR"
status=$?
set -e
echo "::endgroup::"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  cat "$REPORT_DIR/report.md" >> "$GITHUB_STEP_SUMMARY"
fi
exit "$status"
