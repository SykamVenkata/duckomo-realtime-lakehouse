# Duckomo Data Contract

Three layers of schema, each owned by a different part of the system.

## 1. Native frame (owned by the robot)

Produced by the WonderDuck runtime (`robotd`) and printed one per line by `robotctl monitor --json`. Defined in [Hiwonder/wonderduck](https://github.com/Hiwonder/wonderduck), crate `duck-ipc-proto`, struct `RobotState`. Duckomo never changes it.

```json
{"jsonrpc": "2.0", "method": "robot.state", "params": {
  "t": 12.3, "t_ns": 1234567890,
  "move": {"requested": [vx, vy, vyaw], "applied": [vx, vy, vyaw]},
  "head": [neck_pitch, head_pitch, head_yaw, head_roll],
  "policy": "walk",
  "safety": {"fallen": false, "limp": false, "gravity": [x, y, z], "gain": null},
  "loop": {"hz": 49.9, "missed": 3},
  "joints": [15 x rad], "targets": [15 x rad], "velocities": [15 x rad/s], "currents_ma": [15 x mA],
  "servo_status": [15 x {"raw", "load_percent", "voltage", "temperature", "packet_status", "register_status", "moving"}],
  "odom": {"position": [x, y, z], "yaw": rad},
  "imu": {"gyro": [x, y, z], "quat": [w, x, y, z]}
}}
```

Arrays are indexed by joint in this order: left hip yaw, left hip roll, left hip pitch, left knee, left ankle, neck pitch, head pitch, head yaw, head roll, mouth, right hip yaw, right hip roll, right hip pitch, right knee, right ankle.

Notes: `t` and `t_ns` are robot clock values, not wall clock time. `servo_status`, `velocities` and `currents_ma` can be absent in some runtime modes, and `imu` can be missing.

## 2. Envelope v1 (owned by the edge publisher)

```json
{
  "envelope_version": "1",
  "device_id": "duck-01",
  "seq": 1234,
  "captured_at": "2026-12-21T18:04:05.123Z",
  "source": "robotd.monitor",
  "payload": { "...native frame, untouched..." },
  "payload_raw": "only present when the line was not valid JSON"
}
```

| Field | Why it exists |
|---|---|
| `device_id` | the native frame does not say which robot sent it |
| `seq` | gaps show data lost on the edge before it reached MQTT |
| `captured_at` | wall clock event time; the robot only has its own monotonic clock. For replays and backfills pushed faster than real time, `edge_publisher.py --event-time robot` anchors the first frame to the wall clock and spaces later frames by the robot clock |
| `source` | lets other producers (for example the camera or the simulator) share the pipeline |
| `payload_raw` | malformed lines are kept for Bronze instead of disappearing |

## 3. Canonical schema (owned by Duckomo, produced in Silver)

`silver.robot_state`: one row per frame.

| Column | Type | From |
|---|---|---|
| device_id, seq, captured_at, source | envelope | envelope |
| robot_t_s, robot_t_ns | double, long | `t`, `t_ns` |
| policy, fallen, limp | string, bool, bool | `policy`, `safety.*` |
| roll_deg, pitch_deg, yaw_deg | double | derived from `imu.quat` |
| yaw_rate_rad_s | double | `imu.gyro[2]` |
| cmd_vx_m_s, cmd_vyaw_rad_s | double | `move.applied` |
| odom_x_m, odom_y_m, odom_yaw_rad | double | `odom` |
| loop_hz, loop_missed_total | double, long | `loop` |
| supply_voltage_v | double | lowest servo voltage |
| max_servo_temp_c | double | hottest valid servo temperature |
| total_current_ma | double | sum of `currents_ma` |
| dq_issues, is_valid | array, bool | quality rules below |

`silver.servo_readings`: one row per joint per frame, with joint name, position, target, tracking error, velocity, current, load, temperature, voltage and moving flag.

## Quality rules

| Issue | Rule | Effect |
|---|---|---|
| `unparseable` | line was not JSON or has no robot clock | kept in Bronze and Silver, excluded from Gold |
| `unexpected_method` | method is not `robot.state` | excluded from Gold |
| `imu_missing` | no orientation in the frame | excluded from Gold |
| `servo_temp_out_of_range` | any temperature at or above 150 °C | excluded from Gold; bad joint dropped from servo readings |
| `joint_count_mismatch` | joint array is not 15 long | excluded from Gold |
| `late_arrival` | more than 5 s between capture and Kafka | informational only; still valid |
| duplicates | same `(device_id, robot_t_ns)` | removed within a 2 minute watermark; rows with no robot clock are deduplicated on their envelope (`seq`, `captured_at`) instead, so every unparseable line stays in Silver and only a redelivered envelope is dropped |

## Changing the contract

* `qa/frame_contract.py` checks sections 1 and 2 without Spark and runs in QA and UAT. `tests/test_frame_contract.py` keeps its field lists and quality codes in sync with this document, so update both together.

* A change to the native frame is absorbed in `streaming/normalize.py` only.
* A breaking change to the envelope bumps `envelope_version`; the normalizer reads both versions until old data ages out.
* Canonical columns are only added, never renamed or removed, without a new table version.
