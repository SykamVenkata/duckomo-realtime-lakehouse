# Runbook

Operational guide for the local stack. Commands are for PowerShell from the repo root; on macOS or Linux use `make <task>`.

## Start and stop

| Action | Command |
|---|---|
| Start | `.\tasks.ps1 up` |
| Check data | `.\tasks.ps1 inspect` |
| Follow Spark | `.\tasks.ps1 logs` |
| Stop (keep data) | `.\tasks.ps1 down` |
| Reset everything | `.\tasks.ps1 clean` |

End of day: stop the stack, quit Docker Desktop, then `wsl --shutdown` to free memory.

## Health checks

| Check | Command | Healthy |
|---|---|---|
| Containers | `docker compose ps` | five services `Up`, kafka `(healthy)` |
| Edge to MQTT | `docker compose logs --tail 5 duck-sim` | no `spooling` messages |
| MQTT to Kafka | `docker compose logs --tail 5 bridge` | `Forwarded N messages` keeps growing |
| Kafka to Delta | `.\tasks.ps1 inspect` | row counts grow between runs |
| Servo health | `.\tasks.ps1 servo-health` | prints `wrote N rows`; run daily or after a backfill (`DAYS=30` to backfill a month) |

## Common problems

| Symptom | Likely cause | Fix |
|---|---|---|
| `docker` not recognized | Docker Desktop not installed or not started | install, open Docker Desktop, wait for Engine running |
| Gold tables empty | under 4 minutes since start (watermark plus window) | wait, then inspect again |
| Spark exits on start with `unresolved dependency` | Maven Central did not respond to the package download | Spark restarts and retries on its own; once a download succeeds the packages stay in `data/ivy2` and are reused. Check internet and `docker compose logs spark` |
| `inspect` says not created yet | Spark still starting | wait one minute |
| Bridge restarting | Kafka not healthy yet | it retries; check `docker compose ps` |
| Strange config errors after editing on Windows | CRLF line endings | `.gitattributes` enforces LF; re-checkout the file |
| Disk filling up | many small streaming files | `.\tasks.ps1 clean` to reset local data |

## Recovery

* Spark restarts continue from checkpoints in `data/checkpoints`; nothing is reprocessed or lost.
* When upgrading a local stack from v0.1.0 to v0.2.0 or later, Spark cannot reuse the old Silver dedupe state (its key changed). Before the first start, delete `data/checkpoints/silver_robot_state`, `data/checkpoints/gold_device_health_1m` and `data/checkpoints/gold_alerts`; Bronze is untouched and Silver continues from new data.
* To rebuild Silver and Gold from Bronze after a logic fix, stop the stack, delete `data/lake/silver`, `data/lake/gold` and the matching folders in `data/checkpoints`, then start again.
