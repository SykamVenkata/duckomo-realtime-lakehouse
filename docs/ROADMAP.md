# Duckomo Roadmap

Duckomo turns a live walking robot (Hiwonder WonderDuck, 15 servos, IMU, ToF, RK3566 Linux) into a realtime data platform. The goal is a project that shows the full job of a senior data engineer: contracts, ingestion, streaming, quality, modelling, serving, alerting, CI and cost control, on data you can watch being created.

## Guiding decisions

1. **Same edge path for simulator and robot.** The simulator emits exactly what the robot's own runtime emits (`robotctl monitor --json`, JSON-RPC `robot.state` frames). Swapping simulator for robot changes one command, nothing downstream.
2. **Envelope at the edge, contract at Silver.** The edge publisher wraps every native frame in an envelope (device id, wall clock capture time, sequence number, source). The robot's native format never leaks past Silver: a normalizer maps it to Duckomo's canonical schema, so a firmware change only touches the normalizer.
3. **Bronze keeps everything.** Raw envelopes are stored untouched so any bug can be fixed by replaying.
4. **Local first, cloud second.** Everything runs on a laptop with Docker before it touches Azure, which keeps iteration fast and cloud cost near zero.
5. **Built in public, revealed once.** The repo stays private until the robot is live, then goes public with the reveal video.

## Architecture (target)

```
WonderDuck (robotd)                     Laptop / Azure
robotctl monitor --json  ──►  edge publisher  ──MQTT──►  bridge  ──►  Kafka (local) / Event Hubs (Azure)
(or simulator, same format)   envelope + spool                         │
                                                                       ▼
                                             Spark Structured Streaming (local) / Databricks (Azure)
                                             Bronze ─► Silver (normalized, quality flagged) ─► Gold
                                                                       │
                                     Fabric Real-Time Intelligence dashboard, Activator alerts, Power BI
```

## Phases and timeline

| Phase | Window | Outcome |
|---|---|---|
| 1. Local pipeline on native format | Dec 6 to 12 | Simulator in robotd format, edge publisher with store and forward, normalizer, Gold alerts, unit tests and CI |
| 2. Azure | Dec 13 to 19 | Event Hubs ingestion, Databricks streaming with Unity Catalog, Fabric Eventhouse and realtime dashboard, Activator alert to phone when the robot falls |
| 3. Robot live and reveal | about Dec 21 to 26 | Real robot connected end to end, reveal video, repo made public |
| 4. Data products | January | Servo health trends (temperature and current drift), gait metrics, walk session summaries, odometry path maps |
| 5. AI on top | January onwards | Sim to real drift analysis (MuJoCo vs real telemetry), anomaly detection on servo health, natural language Q&A over Gold tables with Azure OpenAI |
| 6. Duckomo™ talks | after the live Fabric stream | A voice agent on the robot: ask Duckomo™ questions out loud, get spoken answers grounded in its own live telemetry, and give safe movement commands (see [Voice agent](#voice-agent-phase-6)) |

## Voice agent (phase 6)

Duckomo™ already has the hardware for a conversation: a microphone in the head, a speaker, a camera, WiFi and a Linux board. Phase 6 adds a loop that listens, understands, acts and speaks.

```
head mic ──► speech to text ──► Claude (Anthropic API) ──► text to speech ──► speaker
                                     │  tool calls
                   ┌─────────────────┼──────────────────┐
                   ▼                 ▼                  ▼
          query live telemetry   safe movement    read robot status
          (Fabric Eventhouse     (small allow     (battery, servo
           KQL, Gold tables)      list, capped)    temps, fall state)
```

Design rules:

1. **Heavy work off the robot.** The RK3566 has under 1 GB of RAM, so speech recognition, the model call and text to speech run in the cloud or on the laptop. The robot handles audio in, audio out and motion.
2. **Answers come from the pipeline.** "How hot is your right knee?" is answered by a KQL query over the same tables the dashboard uses, not guessed.
3. **Motion stays behind the robot's own safety.** A short allow list of tools (walk, stop, sit, nod) with capped speed and duration. The runtime's deadman and fall safety are never bypassed, and "stop" always wins.
4. **Secrets stay out of git.** The API key lives in the same local `.env` as the Eventstream keys, on the laptop or robot only.
5. **Honest branding.** Credit the model provider as a tool ("built with Claude"); Duckomo™ is not an Anthropic product, partnership or endorsement.

Definition of done: Duckomo™ answers three questions about its own live data out loud, and walks forward and stops on voice command, with the whole conversation logged as events in Bronze.

## Data products

| Table | Grain | Used for |
|---|---|---|
| `silver.robot_state` | one row per frame | everything downstream |
| `silver.servo_readings` | one row per joint per frame | servo health, gait |
| `gold.device_health_1m` | device, 1 minute | live dashboard tiles |
| `gold.alerts` | one row per alert | fall, overheat, low voltage, control loop overrun |
| `gold.walk_sessions` | one row per walk | displacement, duration, falls, max temperature |
| `gold.servo_health_daily` | device, joint, day | predictive maintenance view, drift against the previous week |

## Alert rules

| Alert | Rule | Why |
|---|---|---|
| `FALL_DETECTED` | `safety.fallen` is true | the runtime's own fall flag |
| `TILT_WARNING` | trunk roll or pitch beyond 45° while not fallen | early warning before a fall |
| `SERVO_OVERHEAT` | any servo case temperature above 65 °C | knees heat up first on long walks |
| `LOW_VOLTAGE` | supply below 7.0 V | matches the runtime's own default low voltage threshold |
| `LOOP_OVERRUN` | control loop missed ticks increased | the robot is struggling to keep its 50 Hz loop |

## LinkedIn content plan

Before the reveal (robot not named):
1. Why I am building a realtime platform for a physical device
2. Designing an event envelope: what the device sends vs what the platform needs
3. Store and forward at the edge: never losing data when WiFi drops
4. Bronze, Silver, Gold for sensor data, and why device formats stop at Silver
5. Data quality on telemetry: dropouts, impossible readings, late events, duplicates

Reveal: short video of the robot walking with the live dashboard beside it, and the repo going public.

After the reveal: one post per milestone (Azure move, fall alert on my phone, servo health trends, sim to real drift).

## Definition of done for each phase

* Runs from a clean clone with the commands in the README
* Tests pass in CI
* README and this roadmap updated
* One short post or video showing it working
