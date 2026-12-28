# Robot day one

The plan for the day Duckomo™ arrives: from the box to live frames in Fabric, with a check at every step so a surprise in the real firmware is found before it reaches Silver. Allow an afternoon.

Everything below works the same whether the edge publisher runs on the robot (step 5) or on the laptop over SSH (step 4), so start with the laptop and move to the robot once it is proven.

## 0. Before it arrives

- [ ] v0.2.0 is tagged and released; `main` is green.
- [ ] Fabric: the `00_robot_state_function.kql` function and the dashboard from [FABRIC.md](FABRIC.md) work with the simulator streaming (`--sink kafka --env-file .env`).
- [ ] Activator fall rule (`50_activator_fall.kql`) reaches your phone with the simulator.
- [ ] A local `.env` with the Eventstream Kafka keys works from the laptop.

## 1. Power, network, SSH

- [ ] Charge the battery fully. The simulator models 8.4 V full and warns below 7.0 V; the first real numbers tell whether those hold.
- [ ] Join the robot to the same WiFi as the laptop and note its IP.
- [ ] `ssh <robot-user>@<robot-ip>` works.
- [ ] On the robot: `which robotctl`, `python3 --version` (the edge publisher needs Python 3.8 or newer and only the standard library for `--sink stdout`), `uname -m`, free disk space for the spool (`df -h /var/lib`).

## 2. First contact capture

With the robot standing still, then walking for part of the minute:

```bash
make robot-check ROBOT=<robot-user>@<robot-ip>
# same as:
ssh <robot-user>@<robot-ip> 'timeout 60 robotctl monitor --json' > data/robot/first_contact.jsonl
python qa/robot_preflight.py data/robot/first_contact.jsonl --report data/robot/first_contact_report.md
```

- [ ] Result is READY. If NOT READY, the report names each blocker. A changed field is absorbed in `streaming/normalize.py`, the data contract and `qa/frame_contract.py` together, never downstream; open a pull request and let QA prove it before going further.
- [ ] Read the notes: fields the contract does not list yet, optional blocks that never appear (servo health needs `servo_status`), frame rate, temperature and voltage ranges.
- [ ] The capture lands in `data/robot/`, which git ignores (it is real device data); a trimmed copy can become a test fixture later.

## 3. Real frames through UAT logic, offline

```bash
python edge/edge_publisher.py --sink stdout --source robotd.monitor --event-time robot < first_contact.jsonl > bronze.jsonl
python qa/frame_contract.py bronze.jsonl --envelopes
```

- [ ] Zero contract violations on the envelopes as well. With pyspark installed, `python qa/bronze_to_silver_check.py bronze.jsonl` shows the Silver and walk counts the real minute produces.

## 4. Live over SSH from the laptop (no install on the robot)

```bash
ssh <robot-user>@<robot-ip> 'robotctl monitor --json' \
  | python edge/edge_publisher.py --env-file .env --sink kafka --source robotd.monitor --device-id duck-01
```

- [ ] `41_edge_seq_gaps.kql` shows envelopes arriving and no losses; `40_data_quality.kql` shows mostly `none`.
- [ ] `10_device_health_1m.kql` and the dashboard move while the robot walks.
- [ ] Walk for a minute, stop for ten seconds, walk again: `30_walk_sessions.kql` shows two walks.
- [ ] Fall alert: with the robot on a soft surface and powered, lay it gently on its side (do not drop it). `50_activator_fall.kql` returns a row and Activator alerts the phone.
- [ ] WiFi drop: switch the laptop WiFi off for 30 seconds and back on. Over SSH the stream pauses; this is what the on robot spool in step 5 fixes.

## 5. Edge publisher on the robot (store and forward through WiFi drops)

Copy the publisher and its settings, then install the service:

```bash
scp edge/edge_publisher.py edge/requirements.txt edge/robot/duckomo-edge.service <robot-user>@<robot-ip>:/tmp/
scp .env <robot-user>@<robot-ip>:/tmp/duckomo.env
ssh <robot-user>@<robot-ip>
sudo apt install -y python3-venv
sudo mkdir -p /opt/duckomo && sudo mv /tmp/edge_publisher.py /tmp/requirements.txt /opt/duckomo/
sudo mv /tmp/duckomo.env /opt/duckomo/.env && sudo chown <robot-user> /opt/duckomo/.env && sudo chmod 600 /opt/duckomo/.env
sudo python3 -m venv /opt/duckomo/.venv && sudo /opt/duckomo/.venv/bin/pip install -r /opt/duckomo/requirements.txt
sudo mv /tmp/duckomo-edge.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now duckomo-edge
journalctl -u duckomo-edge -f
```

The service runs as the robot user (`wonderduck` on the WonderDuck image), so that user owns `.env`. It sets `EDGE_SINK=kafka`, `DEVICE_ID=duck-01` and the path to `robotctl`, which on the WonderDuck image is `~/wonderduck/target/release/robotctl` and not on `PATH`; edit `User=` and `ROBOTCTL=` in the unit if your robot differs. The `.env` on the robot only needs the Kafka keys (or `EDGE_SINK=mqtt` with `MQTT_HOST` for the local stack). It is a secret: it stays on the robot and the laptop, never in git.

The robot clock must be right, since frames are stamped with wall clock time: `timedatectl` should show `System clock synchronized: yes` and the correct universal time. The time zone does not matter (the WonderDuck image ships set to Asia/Shanghai).

To stop streaming for a while: `sudo systemctl stop duckomo-edge`. To stop it starting at boot: `sudo systemctl disable duckomo-edge`.

- [ ] `journalctl` shows `kafka sink ready` and no repeated errors.
- [ ] WiFi drop test again, this time on the robot (move it out of range for 30 seconds): the log shows spooling, then the backlog is replayed; `41_edge_seq_gaps.kql` shows no losses and `late_arrival` rows appear in Silver as designed.
- [ ] Reboot the robot: the service starts on its own and frames resume.

## 6. Sign off

- [ ] Run `uat` on `main` if any code changed during the day, and sign off as usual.
- [ ] Note in an issue: preflight result, frame rate, temperature and voltage seen, any firmware fields to add, and the dashboard screenshot for the reveal.
