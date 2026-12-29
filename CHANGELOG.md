# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/). Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]
### Added
- Voice on the robot: "Doctor Mom", "Doc Moe" and other two word splits of his name (doctor, doc, duck or dock followed by a short "m" word) now wake him
- Voice on the robot moves his beak while he talks: each sound is measured every 40 ms and sent to robotd as the `robot.mouth` intent (newline delimited JSON-RPC on `/run/robotd.sock`), wider on loud syllables, closed in pauses and at the end. It works while he is standing; `BEAK=0` turns it off
- Voice on the robot speaks Telugu: every clip is transcribed in English and Telugu at the same time and the more confident result wins (`SPEECH_LOCALES`), since automatic language identification heard Telugu as English, "Duckomo" in Telugu script wakes him, the brain answers in the language of the question, and Telugu answers use a Telugu neural voice (`TTS_VOICE_TE`, default `te-IN-MohanNeural`) with his duck pitch. A Telugu question always gets a Telugu answer, and after empty clips in a row (a fan or charger hum) the voice detector needs a louder sound, so steady noise stops costing speech to text calls
- Voice on the robot polish from a long real test: spoken answers are trimmed to whole sentences of about 30 words (`ANSWER_WORDS`) with "Want to hear more?", "yes" after that offer searches again instead of making the rest up, any bracketed tag such as "[oh wow!]" is never read out, "can you hear me" no longer triggers a web search, and "Napomo" and "Buffalo" wake him
- Voice on the robot: questions about things that change (who holds a role, news, prices, scores, anything current or today) always search the web first instead of answering from the model's old memory, and he no longer stops mid sentence after abbreviations like "U.S." or "Dr.". For maths, logic and trick questions he works it out step by step in hidden `<think>` text (logged, never spoken) and checks for the trap answer, then says numbers in plain words. Mood tags in the middle of an answer are no longer read out, and he waits for a longer pause (0.9 s) before treating a question as finished. He now knows the exact local time (his process uses `DUCK_TIMEZONE`, since the system zone is locked to another country), never searches for the time or date, and his log shows local time. More sound-alikes wake him ("Bakamau", "Bacono", "Botanov") while words like "Batman" or "bacon and" do not
- Voice on the robot answers with the web: the brain uses the Azure OpenAI Responses API with the `web_search` tool for current questions, knows today's date, and optionally his home city (`DUCK_CITY`) for local answers. Citation links are stripped before speaking, and it falls back to plain answers when the tool is unavailable. He also speaks a little slower (`TTS_RATE` -12%) with a short breath between sentences (`SENTENCE_GAP`). After a search he gives the single most interesting fact and offers more
- Voice on the robot talks more like a person: a quick "Hmm..." or "Ooh!" plays while the brain works (cached at start up, so it is instant), about half his answers use one natural filler or reaction, and "..." becomes a short spoken pause. He is louder: SoX evens out quiet syllables and normalizes every sound (`VOICE_LOUD`), and the codec output volume is set to the top before each sound
- Voice on the robot hears from further away and wakes more reliably: mic gain 75%, a SoX filter for the motor hum, a more sensitive voice detector, sound alike matching for "Duckomo" plus more logged misspellings, and `almost woke` log lines for near misses. In a follow up window, "not now", "stop", "thanks" or "bye" end the conversation instead of getting an answer. "Quack quack", "Good morning" and "Wake up" also wake him. His voice is now a cartoon duck: the Azure neural voice `en-US-GuyNeural` with emotion styles, raised in pitch and shifted up with SoX (`NEURAL_FX`)
- `voice/robot/`: Duckomo™ talks with no laptop. `duckomo_listen.py` runs on the robot as `duckomo-voice.service`: his onboard mic (codec input `Mic2R` on the standard driver, unused `Line1` inputs off), Azure AI Speech fast transcription with a phrase list for the wake word "Duckomo", a 20 second follow up window, the Foundry brain picking a feeling tag for each answer, and an Azure AI Speech neural voice with that emotion, spoken sentence by sentence, with espeak-ng as the fallback. Standard library only, so it runs on the robot's Python 3.8
- `fabric/kql/01_devices.kql`: a `devices` table in the Eventhouse that names each `device_id` (`duck-01` is Duckomo™, `duck-sim-cloud` is the cloud simulator). IDs never change, so history stays together; display names can change any time. The type column is `device_type`, since `kind` is reserved in KQL
- `voice/`: Duckomo™ answers out loud from his own speaker. Whisper listens on the laptop, a model deployed in Microsoft Foundry answers in his persona, and espeak-ng speaks through Hiwonder's `audio-output.py`, which holds the speaker amplifier on while sound plays. `voice/README.md` covers the one time robot and laptop setup. His voice is an original cartoon duck voice: espeak-ng shifted up with SoX (`VOICE_EFFECT`)
- Robot day one kit: `qa/robot_preflight.py` checks a first capture of `robotctl monitor --json` (contract, frame rate, clock, unknown firmware fields, missing optional blocks, temperature and voltage ranges) and says READY or NOT READY; `edge/robot/duckomo-edge.service` runs the edge publisher on the robot with a persistent spool; `docs/ROBOT_DAY_ONE.md` is the step by step plan
- `edge_publisher.py --event-time robot` (or `EDGE_EVENT_TIME=robot`): for replays and backfills pushed faster than real time, `captured_at` follows the robot clock from a wall clock anchor, so Gold windows and walk sessions stay correct. Wall clock stays the default for the live robot
- UAT now measures `gold.walk_sessions` (count, walks with a fall, average and longest walk, displacement) with a gate that walks are built; `make twin` replays with robot clock time
- Fabric KQL pack (`fabric/kql`, `docs/FABRIC.md`): a `RobotState()` function over `robot_telemetry_raw` with the Silver quality rules and dedupe, plus device health, alerts, walk sessions, data quality, edge sequence gaps and an Activator fall trigger, with tests that keep thresholds and quality codes in step with the Spark pipeline
- `gold.servo_health_daily`: daily batch job (`streaming/servo_health_daily.py`, `make servo-health`) with temperature, current, tracking error, load and moving share per device, joint and day, plus drift against the previous 7 days; it overwrites only the recomputed days, so reruns and backfills are safe, and the end to end smoke test runs it
- Fabric Silver and Gold notebook (`fabric/notebooks/nb_duckomo_medallion.ipynb`): reads the Eventstream Bronze table and writes `robot_state` and `servo_readings` to the Silver lakehouse and `device_health_1m`, `alerts`, `walk_sessions` and `servo_health_daily` to the Gold lakehouse, overwriting only the last few days so scheduled runs and reruns are safe. It is generated from `streaming/` by `scripts/build_fabric_notebook.py` (`make fabric-notebook`), and a test fails when it is out of date
- `scripts/youtube_feed.py`: the live-status workflow also turns the public YouTube channel feed into `videos.json` (title, link, date, views, thumbnail and Simulation, Real duck or Pipeline tags) for the Videos section on https://duckomo.com, keeping the previous file when the feed is down
- `scripts/fabric_status.py`: the live-status workflow also reads the real Fabric workspace with a read only service principal (Viewer) and writes `fabric.json`: stream freshness (live, recent, idle) and event counts from the Eventhouse, 24 hour quality and alert minutes from `RobotState()`, workspace items, the last Silver and Gold notebook run and capacity state. Only counts, states and times are published; when Fabric is unreachable the last values are kept and marked stale
- `cloud-stream` workflow: every hour at :05 it runs the seeded simulator in real time for 10 minutes and sends it through `edge_publisher.py --sink kafka` to the Fabric Eventstream custom endpoint, as device `duck-sim-cloud` with source `duck_simulator_cloud`, so the real Eventstream, Eventhouse, dashboard and alerts stay active without a laptop running. It skips cleanly when the Eventstream secrets are missing; turn it off when the real robot streams
- Live status for https://duckomo.com: the hourly `live-status` workflow runs the seeded simulator through the UAT path (Bronze, contract checks, Spark Silver and Gold walk sessions) and `scripts/live_status.py` publishes `status.json` and `history.json` on the `live-status` branch with pipeline gates, data quality, clean frame telemetry and repository facts. Telemetry is labelled simulated until the real robot streams
- `streaming/fabric_batch.py`: the Eventstream table adapter (payload as a struct or a JSON string) and the batch Silver and Gold steps, with Spark tests in the QA Spark job
### Changed
- `edge/robot/duckomo-edge.service` matches the real WonderDuck image: it runs as `wonderduck` instead of root, sets `EDGE_SINK=kafka` and `DEVICE_ID=duck-01`, and calls `robotctl` by its full path, since it is not on `PATH`. `docs/ROBOT_DAY_ONE.md` step 5 adds `python3-venv`, `.env` ownership, the clock check and how to stop streaming. `edge/requirements.txt` installs on the robot's Python 3.8, which the newest `paho-mqtt` release does not support
- `gold.device_health_1m` and `gold.alerts` are built by `to_device_health_1m()` and `to_alerts()` in `streaming/telemetry_stream.py`, so the streaming job and the Fabric notebook share them
- The edge publisher runs on Python 3.8 or newer, since it runs on the robot's own Python
- README: a live stream command for Windows (`cmd /c` with `python -u`), since Windows PowerShell holds back piped output until the simulator exits

## [0.2.0] - 2026-12-14
### Added
- `gold.walk_sessions`: one row per walk per device (session window on capture time, 5 second gap) with duration from the robot clock, straight line displacement, fall frames, hottest servo and lowest voltage
- Twin publisher (`twin/twin_publisher.py`, `make twin`): replays a recorded MuJoCo rollout as `robot.state` frames in the `robotctl monitor --json` format, documented in `docs/TWIN.md`
- Kafka sink in the edge publisher for Microsoft Fabric Eventstream, Azure Event Hubs and local Kafka, with the same store and forward spool, plus `--env-file`
- Fabric setup: Eventstream with Eventhouse and Bronze lakehouse destinations, dev, test and prod workspaces with a deployment pipeline
- Digital twin: walking policy trained with Hiwonder wonderduck_rl and replayed in the browser viewer
- One command dev setup: `install`, `format`, `check` and `sim` targets in the Makefile and `tasks.ps1`
- `docs/ENVIRONMENTS.md` describing the dev, QA, UAT and prod environments
- QA workflow on every pull request: lint, unit tests with coverage, seeded simulator smoke runs validated against the data contract, and a `robotctl monitor --json` format test, behind one required `QA passed` check
- `qa/frame_contract.py`, a Spark free validator for native frames and Bronze envelopes that separates expected quality issues from contract violations
- Manual `uat` workflow and `make uat`: a long seeded simulator session with faults to Bronze, the streaming normalizer run over Bronze in batch Spark, and a pass or fail report uploaded as an artifact
- `docs/UAT_CHECKLIST.md` with the sign off steps
- Release workflow on `v*` tags: verifies the tag is on `main`, runs the tests, builds notes from CHANGELOG.md and creates a draft GitHub release behind the `prod` environment
- Release steps and the repo settings to switch on (main ruleset, required `QA passed` check, `prod` environment with a required reviewer, tag ruleset) in `docs/ENVIRONMENTS.md`
### Changed
- CI no longer repeats lint and tests on pull requests (QA runs them); it keeps the end to end smoke test on pull requests and runs everything on `main`
- Spark packages are cached in `data/ivy2`, shared by the `spark` and `inspect` services and cached in CI, so restarts, `inspect` and the end to end smoke test no longer download them from Maven Central every time
- `.env.example` lists every setting the services read, with placeholders only
- Project name in docs is now Duckomo (identifiers such as MQTT topics are unchanged)
- pre-commit-hooks checks run as Python modules so they work with Windows Smart App Control on
- Engineering foundation: pre-commit (ruff, gitleaks), pinned tooling, task runners, editor and line ending config
- CI: lint, unit and contract tests, end to end smoke test
- Architecture docs (C4), ADRs 0001 to 0005, runbook, contributing and security guides
- Issue and pull request templates, CODEOWNERS, Dependabot
### Fixed
- Silver dedupe no longer collapses unparseable rows: rows with no robot clock shared a null natural key, so they now get a key from their envelope (`seq`, `captured_at`) and every unparseable line stays in Silver as the data contract says, while a redelivered envelope is still dropped once (`dedupe_robot_state` in `normalize.py`, used by the streaming job and UAT, with a UAT gate and Spark regression tests in a new QA job). Reset the Silver and Gold checkpoints once when upgrading a local stack (see RUNBOOK)

## [0.1.0] - 2026-12-06
### Added
- WonderDuck simulator emitting native `robot.state` frames
- Edge publisher with envelope v1 and store and forward
- MQTT to Kafka bridge
- Spark Structured Streaming medallion pipeline with normalizer, quality flags, deduplication, health aggregates and alerts
- Data contract and roadmap
