![Duckomo™, the robot duck: an open source, real time data engineering project. Robot, Kafka, Eventstream, Eventhouse and Lakehouse on Microsoft Fabric. WonderDuck model © Hiwonder, unofficial community project.](docs/assets/social-preview.png)

# Duckomo™: Realtime Lakehouse for a Robot Duck

[![CI](https://github.com/SykamVenkata/duckomo-realtime-lakehouse/actions/workflows/ci.yml/badge.svg)](https://github.com/SykamVenkata/duckomo-realtime-lakehouse/actions/workflows/ci.yml) ![License: MIT (code)](https://img.shields.io/badge/license-MIT%20%28code%29-blue) ![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB) ![Spark 3.5](https://img.shields.io/badge/Spark-3.5-E25A1C) ![Delta Lake 3.2](https://img.shields.io/badge/Delta%20Lake-3.2-00ADD8) ![Kafka](https://img.shields.io/badge/Kafka-3.9-231F20)

**Duckomo™** is my small walking robot duck, and this repo is the realtime data platform built around him. Every frame the robot's control runtime produces (15 joints, servo temperatures and currents, IMU orientation, odometry, fall state) is captured at the edge, streamed through MQTT and Kafka, and modelled into a Bronze, Silver and Gold lakehouse with data quality checks and live alerts.

**Created and maintained by [Narendra Sykam](https://www.linkedin.com/in/vnarendrasykam/)**, Senior Data Engineer. Duckomo™ is my personal open source data engineering project.

**Follow the build:** weekly notes in [Duckumentation](https://www.linkedin.com/newsletters/7536956762021703681/), my LinkedIn newsletter.

[![Website](https://img.shields.io/badge/Website-https%3A%2F%2Fduckomo.com-0B7D73?style=for-the-badge)](https://duckomo.com) [![YouTube](https://img.shields.io/badge/YouTube-%40theduckomo-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://www.youtube.com/@theduckomo) [![X](https://img.shields.io/badge/X-%40theduckomo-000000?style=for-the-badge&logo=x&logoColor=white)](https://x.com/theduckomo) [![Instagram](https://img.shields.io/badge/Instagram-%40theduckomo-E4405F?style=for-the-badge&logo=instagram&logoColor=white)](https://www.instagram.com/theduckomo/) [![TikTok](https://img.shields.io/badge/TikTok-%40duckomo-000000?style=for-the-badge&logo=tiktok&logoColor=white)](https://www.tiktok.com/@duckomo) [![Facebook](https://img.shields.io/badge/Facebook-theduckomo-0866FF?style=for-the-badge&logo=facebook&logoColor=white)](https://www.facebook.com/theduckomo) [![LinkedIn](https://img.shields.io/badge/LinkedIn-Narendra%20Sykam-0A66C2?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxNiAxNiIgZmlsbD0id2hpdGUiPjxwYXRoIGQ9Ik0wIDEuMTQ2QzAgLjUxMy41MjYgMCAxLjE3NSAwaDEzLjY1QzE1LjQ3NCAwIDE2IC41MTMgMTYgMS4xNDZ2MTMuNzA4YzAgLjYzMy0uNTI2IDEuMTQ2LTEuMTc1IDEuMTQ2SDEuMTc1Qy41MjYgMTYgMCAxNS40ODcgMCAxNC44NTR6bTQuOTQzIDEyLjI0OFY2LjE2OUgyLjU0MnY3LjIyNXptLTEuMi04LjIxMmMuODM3IDAgMS4zNTgtLjU1NCAxLjM1OC0xLjI0OC0uMDE1LS43MDktLjUyLTEuMjQ4LTEuMzQyLTEuMjQ4UzIuNCAzLjIyNiAyLjQgMy45MzRjMCAuNjk0LjUyMSAxLjI0OCAxLjMyNyAxLjI0OHptNC45MDggOC4yMTJWOS4zNTljMC0uMjE2LjAxNi0uNDMyLjA4LS41ODYuMTczLS40MzEuNTY4LS44NzggMS4yMzItLjg3OC44NjkgMCAxLjIxNi42NjIgMS4yMTYgMS42MzR2My44NjVoMi40MDFWOS4yNWMwLTIuMjItMS4xODQtMy4yNTItMi43NjQtMy4yNTItMS4yNzQgMC0xLjg0NS43LTIuMTY1IDEuMTkzdi4wMjVoLS4wMTZsLjAxNi0uMDI1VjYuMTY5aC0yLjRjLjAzLjY3OCAwIDcuMjI1IDAgNy4yMjV6Ii8%2BPC9zdmc%2B&logoColor=white)](https://www.linkedin.com/in/vnarendrasykam/) [![Newsletter](https://img.shields.io/badge/Newsletter-Duckumentation-0A66C2?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxNiAxNiIgZmlsbD0id2hpdGUiPjxwYXRoIGQ9Ik0wIDEuMTQ2QzAgLjUxMy41MjYgMCAxLjE3NSAwaDEzLjY1QzE1LjQ3NCAwIDE2IC41MTMgMTYgMS4xNDZ2MTMuNzA4YzAgLjYzMy0uNTI2IDEuMTQ2LTEuMTc1IDEuMTQ2SDEuMTc1Qy41MjYgMTYgMCAxNS40ODcgMCAxNC44NTR6bTQuOTQzIDEyLjI0OFY2LjE2OUgyLjU0MnY3LjIyNXptLTEuMi04LjIxMmMuODM3IDAgMS4zNTgtLjU1NCAxLjM1OC0xLjI0OC0uMDE1LS43MDktLjUyLTEuMjQ4LTEuMzQyLTEuMjQ4UzIuNCAzLjIyNiAyLjQgMy45MzRjMCAuNjk0LjUyMSAxLjI0OCAxLjMyNyAxLjI0OHptNC45MDggOC4yMTJWOS4zNTljMC0uMjE2LjAxNi0uNDMyLjA4LS41ODYuMTczLS40MzEuNTY4LS44NzggMS4yMzItLjg3OC44NjkgMCAxLjIxNi42NjIgMS4yMTYgMS42MzR2My44NjVoMi40MDFWOS4yNWMwLTIuMjItMS4xODQtMy4yNTItMi43NjQtMy4yNTItMS4yNzQgMC0xLjg0NS43LTIuMTY1IDEuMTkzdi4wMjVoLS4wMTZsLjAxNi0uMDI1VjYuMTY5aC0yLjRjLjAzLjY3OCAwIDcuMjI1IDAgNy4yMjV6Ii8%2BPC9zdmc%2B&logoColor=white)](https://www.linkedin.com/newsletters/7536956762021703681/)

The pipeline runs locally with Docker, and the same edge publisher already streams live into **Microsoft Fabric** (Eventstream, Eventhouse and a Bronze lakehouse) with a config change only.

## Architecture

```mermaid
flowchart LR
    R["robotctl monitor --json<br/>(robot or simulator)"] --> E["Edge publisher<br/>envelope + store and forward"]
    E -->|MQTT| M[Mosquitto]
    M --> B[Bridge]
    B -->|key = device_id| K[("Kafka<br/>robot.telemetry.raw")]
    K --> S[Spark Structured Streaming]
    S --> BR[("Bronze<br/>envelopes")]
    S --> N{{"Normalizer<br/>native to canonical"}}
    N --> SI[("Silver<br/>robot_state")]
    N --> SV[("Silver<br/>servo_readings")]
    SI --> G1[("Gold<br/>device_health_1m")]
    SI --> G2[("Gold<br/>alerts")]
    SI --> G3[("Gold<br/>walk_sessions")]
```

### Design choices

* **The simulator speaks the robot's own format.** It emits the exact JSON-RPC `robot.state` lines that the robot's runtime prints with `robotctl monitor --json`, so switching from simulated to real data changes one command and nothing downstream.
* **Envelope at the edge.** The robot's frames have no device id and no wall clock time, so the edge publisher adds both, plus a sequence number to detect loss on the edge.
* **Store and forward.** If the broker is unreachable the edge publisher spools to disk and replays in order on reconnect. Nothing is lost when WiFi drops; replayed events are flagged as late.
* **Device format stops at Silver.** Only `streaming/normalize.py` knows the native format. A firmware change touches one file.
* **Natural key deduplication.** Repeated frames carry the same robot clock, so duplicates are removed on `(device_id, robot_t_ns)` instead of trusting transport ids.
* **Bronze never drops data.** Even malformed lines are kept, so any bug can be fixed by replaying.

## Live on Microsoft Fabric

The edge publisher can send envelopes straight to a Fabric Eventstream custom endpoint over the Kafka protocol (it works the same against Azure Event Hubs or local Kafka). The Eventstream fans out to an Eventhouse for realtime KQL and to the Bronze lakehouse as a Delta table.

```mermaid
flowchart LR
    SIM["simulator or robot<br/>robot.state frames"] --> EP["edge publisher<br/>--sink kafka"]
    EP -->|Kafka protocol, SASL_SSL| ES[["Fabric Eventstream<br/>es_duckomo_telemetry"]]
    ES --> EH[("Eventhouse (KQL)<br/>robot_telemetry_raw")]
    ES --> LH[("Lakehouse Bronze<br/>robot_telemetry_raw")]
    LH --> NB["notebook<br/>nb_duckomo_medallion"]
    NB --> SV[("Lakehouse Silver<br/>robot_state, servo_readings")]
    SV --> NB
    NB --> GD[("Lakehouse Gold<br/>health, alerts, walks, servo health")]
```

Settings come from a local, git ignored `.env` (`KAFKA_BOOTSTRAP`, `KAFKA_TOPIC`, `EVENTHUB_CONNECTION_STRING`), copied from the Eventstream source's Kafka keys:

```powershell
.\.venv\Scripts\python.exe simulator\duck_simulator.py --hz 10 --count 600 | .\.venv\Scripts\python.exe edge\edge_publisher.py --env-file .env --sink kafka --source duck_simulator
```

For a live stream that runs until you press Ctrl+C, run the same pipe through `cmd` with unbuffered Python. Windows PowerShell holds back a native command's output until that command exits, so without `--count` nothing reaches the publisher and it never prints `kafka sink ready`:

```powershell
cmd /c ".venv\Scripts\python.exe -u simulator\duck_simulator.py --hz 10 | .venv\Scripts\python.exe -u edge\edge_publisher.py --env-file .env --sink kafka --source duck_simulator"
```

Within a few seconds the publisher prints `[edge] kafka sink ready`, then `[edge] sent 100 envelopes` about every 10 seconds.

First query in the Eventhouse:

```kusto
robot_telemetry_raw
| extend policy = tostring(payload.params.policy), fallen = tobool(payload.params.safety.fallen), ts = todatetime(captured_at)
| summarize frames = count(), first_seen = min(ts), last_seen = max(ts), max_seq = max(toint(seq)), fall_frames = countif(fallen) by device_id, source, policy
```

The notebook [`nb_duckomo_medallion`](fabric/notebooks/nb_duckomo_medallion.ipynb) builds the Silver and Gold lakehouses from Bronze on a schedule, with the same rules as the local Spark pipeline: it is generated from `streaming/`, so the two never drift apart. Setup in [docs/FABRIC.md](docs/FABRIC.md).

The Fabric workspaces follow a dev, test and prod layout promoted through a deployment pipeline, with separate Bronze, Silver and Gold lakehouses.

## Digital twin

Duckomo™ also learns new skills in simulation before trying them for real. The walking policy is trained with Hiwonder's open source [wonderduck_rl](https://github.com/Hiwonder/wonderduck_rl) (MuJoCo Warp, PPO): 3,000 iterations on a laptop RTX 4070, exported to ONNX and replayed in the browser viewer. The [twin publisher](docs/TWIN.md) replays a recorded rollout of the simulated duck's joints, IMU and fall state as `robot.state` frames, so the trained gait itself feeds the lakehouse.

## Documentation

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | C4 diagrams, components, delivery guarantees |
| [Data contract](docs/DATA_CONTRACT.md) | native frame, envelope v1, canonical schema, quality rules |
| [Decision records](docs/adr/) | why MQTT, why the envelope, why Delta, why Terraform |
| [Runbook](docs/RUNBOOK.md) | start, stop, health checks, troubleshooting, recovery |
| [Robot day one](docs/ROBOT_DAY_ONE.md) | from the box to live frames: first contact preflight, SSH stream, edge service on the robot |
| [Fabric](docs/FABRIC.md) | KQL for the Eventhouse (Silver view, health, alerts, walks, data quality, Activator fall trigger) and the Silver and Gold lakehouse notebook |
| [Environments](docs/ENVIRONMENTS.md) | dev, QA, UAT and prod: where each runs and how work is promoted |
| [Roadmap](docs/ROADMAP.md) | phases, data products, content plan |
| [Contributing](CONTRIBUTING.md) | setup, branching, commits, pull requests |

## Tables

| Layer | Table | Grain |
|---|---|---|
| Bronze | `bronze/envelopes` | every message as received, plus Kafka partition, offset and ingest time |
| Silver | `silver/robot_state` | one row per frame: orientation, commands, odometry, loop health, power, quality flags |
| Silver | `silver/servo_readings` | one row per joint per frame: position, target, tracking error, current, load, temperature |
| Gold | `gold/device_health_1m` | one row per device per minute |
| Gold | `gold/alerts` | one row per device, alert type and minute, with first seen, last seen and peak value |
| Gold | `gold/servo_health_daily` | one row per device, joint and day: temperature, current, tracking error, load and drift against the previous week (daily batch job) |
| Gold | `gold/walk_sessions` | one row per walk: start and end, duration, straight line displacement, fall frames, hottest servo, lowest voltage |

### Alerts

| Alert | Rule |
|---|---|
| `FALL_DETECTED` | the runtime's own `safety.fallen` flag |
| `TILT_WARNING` | trunk roll or pitch beyond 45° while still standing |
| `SERVO_OVERHEAT` | any servo above 65 °C |
| `LOW_VOLTAGE` | supply below 7.0 V, the runtime's own default threshold |

## Quickstart

Requirements: Docker Desktop. For development also Git and Python 3.12.

On Windows every step has a shortcut: `.\tasks.ps1 setup | lint | test | up | inspect | logs | down | clean` (macOS and Linux: `make <task>`).

```bash
docker compose up -d --build
```

This starts the simulated robot with its edge publisher, Mosquitto, the bridge, Kafka and the Spark streaming job. The first start downloads the Spark packages, so give it a couple of minutes.

See what has landed in the lake:

```bash
docker compose run --rm inspect
```

Watch the raw stream:

```bash
docker compose exec kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic robot.telemetry.raw --max-messages 2
```

Try the edge path without Docker:

```bash
python simulator/duck_simulator.py --count 3 --no-realtime | python edge/edge_publisher.py
```

Pick a scenario to show one situation on demand, for example a fall every ten seconds for the `FALL_DETECTED` alert. The same `--seed` gives the same frames every run:

```bash
python simulator/duck_simulator.py --scenario fall --seed 7 --count 300 --no-realtime | python edge/edge_publisher.py --event-time robot
```

| Scenario | What Duckomo™ does | What it exercises |
|---|---|---|
| `mixed` (default) | wanders between standing, walking, turning, sitting and the odd fall | everything, at random |
| `idle` | stands still | quiet baseline, battery and servos at rest |
| `walk` | walks straight ahead | odometry, walk sessions |
| `turn` | turns on the spot while stepping | yaw rate, heading |
| `slope` | walks up a slope, trunk pitched about 9° forward, legs loaded 40% more | pitch, servo load and heat |
| `fall` | walks 5 s, falls for 2 s, recovers for 2 s, stands for 1 s, and repeats | `FALL_DETECTED` |
| `low_battery` | walks on a nearly flat battery that crosses 7.0 V within a minute and is not swapped | `LOW_VOLTAGE` |
| `overheat_knee` | walks with a worn left knee that starts at 58 °C and passes 65 °C in about half a minute | `SERVO_OVERHEAT` |

Faults from `--fault-rate` are added on top of any scenario. With `make sim`, set `SIM_SCENARIO=fall`.

Send it to Kafka, Azure Event Hubs or a Fabric Eventstream instead (settings in `.env`):

```bash
python simulator/duck_simulator.py --count 600 | python edge/edge_publisher.py --env-file .env --sink kafka
```

Set up the dev tools and run the checks:

```powershell
.\tasks.ps1 setup
.\tasks.ps1 lint
.\tasks.ps1 test
```

Stop everything:

```bash
docker compose down
```

### Connecting the real robot

Check a first capture with `qa/robot_preflight.py`, then stop the simulator and run the same edge publisher on the robot (or pipe it over SSH). The full checklist, including the systemd service in `edge/robot/`, is in [docs/ROBOT_DAY_ONE.md](docs/ROBOT_DAY_ONE.md):

```bash
docker compose stop duck-sim
robotctl monitor --json | python edge_publisher.py --sink mqtt --mqtt-host <laptop-ip> --device-id duck-01
```

## Project layout

```
simulator/   WonderDuck robot.state simulator (same format as robotctl monitor --json)
edge/        edge publisher: envelope, MQTT or Kafka (Fabric, Event Hubs), store and forward
bridge/      MQTT to Kafka / Azure Event Hubs forwarder
streaming/   normalizer, Spark Structured Streaming job, Fabric batch jobs, lake inspection tool
fabric/      Eventhouse KQL and the generated Silver and Gold notebook for Fabric lakehouses
voice/       talk to Duckomo™: Whisper on the laptop, a Microsoft Foundry brain, espeak-ng on his speaker
tests/       contract tests for the simulator and the edge envelope
scripts/     end to end smoke test used by CI
docs/        architecture, data contract, ADRs, runbook, roadmap
```

## Roadmap

- [x] Phase 1: local pipeline on the robot's native telemetry format
- [ ] Phase 2: Microsoft Fabric (Eventstream, Eventhouse, Bronze, realtime dashboard and Activator fall alerts live; Silver and Gold notebook ready to schedule), Azure Event Hubs, Databricks
- [ ] Phase 3: live robot connected end to end
- [ ] Phase 4: servo health trends, gait metrics, walk sessions
- [ ] Phase 5: sim to real drift analysis, anomaly detection, natural language Q&A over Gold

## Acknowledgements

Robot, runtime and simulation by [Hiwonder](https://www.hiwonder.com), credited here as Hiwonder asked.

Duckomo™ is the name of my own Hiwonder WonderDuck. The robot, its runtime and its simulation are Hiwonder's work; this repo is an unofficial community data engineering project, not affiliated with or endorsed by Hiwonder. WonderDuck is a trademark of Hiwonder.

* Native telemetry format: Hiwonder's open source WonderDuck runtime ([Hiwonder/wonderduck](https://github.com/Hiwonder/wonderduck), Apache-2.0). This repo contains no code from it.
* Simulation and policy training: [Hiwonder/wonderduck_rl](https://github.com/Hiwonder/wonderduck_rl). Its code is Apache-2.0 and the WonderDuck robot model and meshes are CC BY-NC-SA 4.0 by Hiwonder. Images and videos of the simulated duck in this project are shared non commercially with credit to Hiwonder, under the same license. This repo does not redistribute the model or meshes.

## License

The code in this repository is licensed under [MIT](LICENSE).

Images and videos of the simulated WonderDuck, including `docs/assets/social-preview.png` and the Duckomo™ launch video, are rendered from Hiwonder's WonderDuck robot model (in places modified by me, such as Duckomo™'s headphones) and are shared under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). WonderDuck model © Hiwonder. The MIT license does not apply to them.
