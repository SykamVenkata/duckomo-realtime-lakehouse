# Fabric: Eventhouse queries and lakehouse notebook

## Eventhouse queries (KQL)

The KQL in [fabric/kql](../fabric/kql) turns the raw envelopes that Eventstream lands in the Eventhouse table `robot_telemetry_raw` into the same views the Spark lakehouse builds, so the realtime dashboard and Activator alerts in Fabric use the rules from [DATA_CONTRACT.md](DATA_CONTRACT.md) and `streaming/telemetry_stream.py`.

| File | What it gives you | Same as |
|---|---|---|
| `00_robot_state_function.kql` | function `RobotState(lookback)`: one row per frame with canonical columns, `dq_issues`, `is_valid` and the Silver dedupe | `silver.robot_state` |
| `01_devices.kql` | table `devices`: a display name, device type, model and home date for each `device_id` (`duck-01` is Duckomo™), so dashboards show names while the ID stays stable | device names |
| `10_device_health_1m.kql` | frames, falls, tilt, hottest servo, lowest voltage, current and loop rate per device per minute | `gold.device_health_1m` |
| `20_alerts.kql` | `FALL_DETECTED`, `TILT_WARNING`, `SERVO_OVERHEAT`, `LOW_VOLTAGE` per device, type and minute, plus `LOOP_OVERRUN` from the roadmap | `gold.alerts` |
| `30_walk_sessions.kql` | one row per walk: duration, displacement, falls, hottest servo | `gold.walk_sessions` |
| `40_data_quality.kql` | frames per quality issue per device and hour | quality rules |
| `41_edge_seq_gaps.kql` | envelopes lost on the edge and edge restarts per hour, from `seq` | envelope `seq` |
| `50_activator_fall.kql` | devices with a fall in the last minute, for an Activator rule | `FALL_DETECTED` |

### Set up

1. In the Fabric workspace, open the Eventhouse KQL database that holds `robot_telemetry_raw` and create a KQL queryset.
2. Run `00_robot_state_function.kql` once. It creates or updates the function `RobotState` in the folder `duckomo`. Run it again after any change to the file.
   Then run the two commands in `01_devices.kql`, one at a time, to create the `devices` table. Run the second again when a device is added or renamed.
3. Run each other file to check it returns rows while the simulator or twin is streaming.
4. Dashboard: add a Real-Time Dashboard with `10` as time charts (servo temperature, supply voltage, loop rate) and a fall card, `20` as a table, `30` as a table of recent walks and `40` as a stacked column chart.
5. Activator: create a rule on `50_activator_fall.kql` that fires when it returns any row, and send it to your phone.

Promote the queryset and dashboard with the workspace through the dev, test and prod deployment pipeline, like the rest of the Fabric items.

### Keeping it in step

* The thresholds in `20_alerts.kql` (45 degrees tilt, 65 °C, 7.0 V) must match `streaming/telemetry_stream.py`; `tests/test_fabric_kql.py` fails when they drift apart.
* `RobotState` mirrors `streaming/normalize.py`. When a quality rule or the dedupe changes there, change the function too.
* `lookback` limits how much raw data each query scans; dashboards use 1 hour, walks and quality use 1 day.
* `payload_raw` is read with `column_ifexists`, so the function works before the first malformed line has added that column to the table.

## Silver and Gold lakehouses (notebook)

[`fabric/notebooks/nb_duckomo_medallion.ipynb`](../fabric/notebooks/nb_duckomo_medallion.ipynb) reads the Bronze table that Eventstream writes to `lh_duckomo_bronze` and builds the same Delta tables as the local streaming job:

| Lakehouse | Table | Grain | Built by |
|---|---|---|---|
| `lh_duckomo_silver` | `robot_state` | one row per frame, quality flagged, deduplicated | `to_robot_state`, `dedupe_robot_state` |
| `lh_duckomo_silver` | `servo_readings` | one row per joint per frame | `to_servo_readings` |
| `lh_duckomo_gold` | `device_health_1m` | device and minute | `to_device_health_1m` |
| `lh_duckomo_gold` | `alerts` | device, alert type and minute | `to_alerts` |
| `lh_duckomo_gold` | `walk_sessions` | one row per walk | `to_walk_sessions` |
| `lh_duckomo_gold` | `servo_health_daily` | device, joint and day, drift against the week before | `to_servo_health_daily` |

Every table has a `day` partition column. A run recomputes the last `LOOKBACK_DAYS` days (3 by default) and overwrites only those days, so a rerun gives the same result, and envelopes replayed late from the edge spool are picked up by the next run. A walk that runs past midnight belongs to the day it started.

### Set up

1. In the `Duckomo-dev` workspace choose **Import**, then **Notebook**, then **From this computer**, and pick `nb_duckomo_medallion.ipynb`.
2. Open the notebook and add the three lakehouses in the explorer: `lh_duckomo_silver` as the default, then `lh_duckomo_bronze` and `lh_duckomo_gold`.
3. Check the parameters cell. `BRONZE_TABLE` is the Eventstream destination table, `robot_telemetry_raw`; leave it empty to use the first Bronze table that has `device_id` and `captured_at`.
4. **Run all.** The last cell prints the rows written to each table.
5. Schedule it (for example every 15 minutes, or hourly) from the notebook's **Schedule** button, or put it in a data pipeline and pass the parameters from there.
6. For a one off backfill, set `LOOKBACK_DAYS` to 30 for a single run, then set it back.

Promote the notebook with the lakehouses through the dev, test and prod deployment pipeline.

### How it reads Bronze

Eventstream writes each top level envelope field as its own column, plus `EventEnqueuedUtcTime` and `EventProcessedUtcTime`. Depending on the destination settings, `payload` lands as a struct or as a JSON string. `eventstream_to_bronze()` in `streaming/fabric_batch.py` handles both and turns each row back into the envelope JSON, so `streaming/normalize.py` stays the only code that knows the robot's wire format. The event hub enqueue time stands in for Kafka time in the `late_arrival` rule.

### Keeping it in step

* The notebook is generated. Change the code in `streaming/`, then run `make fabric-notebook` (or `.\tasks.ps1 fabric-notebook`) and commit the notebook. `tests/test_fabric_notebook.py` fails when it is out of date.
* `tests/test_fabric_batch_spark.py` runs the batch steps and the notebook's own code cells on simulator envelopes in both Eventstream shapes; the QA Spark job runs it on every pull request.
* Edits made inside Fabric are lost at the next import. Make them in the repo instead.
