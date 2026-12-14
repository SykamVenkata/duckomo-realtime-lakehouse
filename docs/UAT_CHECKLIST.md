# UAT checklist

User acceptance for Duckomo™ happens before every release tag. It answers one question: does a long, faulty simulator session still travel from `robotctl monitor --json` lines to Bronze, and from Bronze through the normalizer, exactly as [DATA_CONTRACT.md](DATA_CONTRACT.md) promises?

Owner and sign off: Narendra. Allow about 15 minutes.

## 1. Pick what you are testing

- [ ] The commit is on `main` (or a release candidate branch) and its `QA passed` check is green.
- [ ] Note the commit SHA: `________`

## 2. Run the uat workflow

- [ ] GitHub, Actions, `uat`, Run workflow, on the branch from step 1.
- [ ] Keep the defaults unless there is a reason not to: 36000 frames (one hour at 10 Hz), seed 2026, fault rate 0.01, Spark on.
- [ ] The run finishes green in under 30 minutes. Note the run URL: `________`

To try the same thing on a laptop first: `make uat` (6000 frames, no Spark), or `make uat UAT_FRAMES=36000 UAT_SPARK=true` after `pip install -r qa/requirements-uat.txt` with Java installed.

## 3. Read the report

The report is on the run's summary page and in the `uat-report-<run number>` artifact (`report.md`, `report.json`, the contract and Silver summaries and a 200 line Bronze sample).

- [ ] Result is PASS and every gate says pass.
- [ ] Bronze lines are at least the number of frames (repeated frames add lines, nothing is lost).
- [ ] Contract violations are 0.
- [ ] Faults detected include `imu_missing`, `servo_temp_out_of_range` and `unparseable`, and repeated frames are above 0. These are the faults the simulator injects.
- [ ] Sequence gaps are 0.
- [ ] Silver: invalid rows equal the frames with quality issues in Bronze, so the normalizer and the validator agree.
- [ ] Silver: valid frames with the fall flag and valid frames above 65 °C are both above 0 in a one hour run (the worn left knee runs hot). These feed the `FALL_DETECTED` and `SERVO_OVERHEAT` alerts.
- [ ] Gold: walk sessions are above 0 and some include a fall; average and longest walk look plausible (tens of seconds, a few minutes at most).
- [ ] Silver: duplicates removed equal the repeated frames in Bronze, so dedupe dropped only true repeats and every unparseable row stayed in Silver.

## 4. Optional deeper checks

- [ ] Run `uat` again with a different seed (for example 7) to make sure the pass is not tied to one seed.
- [ ] Full local stack: `make up`, wait two minutes, `make inspect`, and every Bronze, Silver and Gold table has rows. `make down` afterwards.
- [ ] Fabric test workspace: send a short session with the edge publisher and a `.env` that points at the test Eventstream, then run the first Eventhouse query from the README and check that frames and fall frames are counted.

## 5. Sign off

Paste this into the release pull request or a new issue labelled `uat`:

```text
UAT sign off
Commit:        <sha>
uat run:       <url>
Seed / frames: 2026 / 36000
Result:        PASS
Notes:         <anything odd, or none>
Signed off by: Narendra Sykam, <date>
```

Only after sign off: update CHANGELOG.md, then create the version tag (see [ENVIRONMENTS.md](ENVIRONMENTS.md), prod).
