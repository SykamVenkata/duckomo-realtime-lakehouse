# Fabric queries (Eventhouse)

The KQL in [fabric/kql](../fabric/kql) turns the raw envelopes that Eventstream lands in the Eventhouse table `robot_telemetry_raw` into the same views the Spark lakehouse builds, so the realtime dashboard and Activator alerts in Fabric use the rules from [DATA_CONTRACT.md](DATA_CONTRACT.md) and `streaming/telemetry_stream.py`.

| File | What it gives you | Same as |
|---|---|---|
| `00_robot_state_function.kql` | function `RobotState(lookback)`: one row per frame with canonical columns, `dq_issues`, `is_valid` and the Silver dedupe | `silver.robot_state` |
| `10_device_health_1m.kql` | frames, falls, tilt, hottest servo, lowest voltage, current and loop rate per device per minute | `gold.device_health_1m` |
| `20_alerts.kql` | `FALL_DETECTED`, `TILT_WARNING`, `SERVO_OVERHEAT`, `LOW_VOLTAGE` per device, type and minute, plus `LOOP_OVERRUN` from the roadmap | `gold.alerts` |
| `30_walk_sessions.kql` | one row per walk: duration, displacement, falls, hottest servo | `gold.walk_sessions` |
| `40_data_quality.kql` | frames per quality issue per device and hour | quality rules |
| `41_edge_seq_gaps.kql` | envelopes lost on the edge and edge restarts per hour, from `seq` | envelope `seq` |
| `50_activator_fall.kql` | devices with a fall in the last minute, for an Activator rule | `FALL_DETECTED` |

## Set up

1. In the Fabric workspace, open the Eventhouse KQL database that holds `robot_telemetry_raw` and create a KQL queryset.
2. Run `00_robot_state_function.kql` once. It creates or updates the function `RobotState` in the folder `duckomo`. Run it again after any change to the file.
3. Run each other file to check it returns rows while the simulator or twin is streaming.
4. Dashboard: add a Real-Time Dashboard with `10` as time charts (servo temperature, supply voltage, loop rate) and a fall card, `20` as a table, `30` as a table of recent walks and `40` as a stacked column chart.
5. Activator: create a rule on `50_activator_fall.kql` that fires when it returns any row, and send it to your phone.

Promote the queryset and dashboard with the workspace through the dev, test and prod deployment pipeline, like the rest of the Fabric items.

## Keeping it in step

* The thresholds in `20_alerts.kql` (45 degrees tilt, 65 °C, 7.0 V) must match `streaming/telemetry_stream.py`; `tests/test_fabric_kql.py` fails when they drift apart.
* `RobotState` mirrors `streaming/normalize.py`. When a quality rule or the dedupe changes there, change the function too.
* `lookback` limits how much raw data each query scans; dashboards use 1 hour, walks and quality use 1 day.
* `payload_raw` is read with `column_ifexists`, so the function works before the first malformed line has added that column to the table.
