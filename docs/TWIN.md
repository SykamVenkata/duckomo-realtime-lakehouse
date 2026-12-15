# Digital twin publisher

The twin publisher lets the simulated Duckomo™ feed the same pipeline as the real robot. It replays a rollout recorded from a MuJoCo walk and prints `robot.state` frames in the exact `robotctl monitor --json` format, so the edge publisher, Bronze, Silver and Gold cannot tell the twin from the robot or the simulator.

```bash
python twin/twin_publisher.py rollout.jsonl | python edge/edge_publisher.py --sink stdout --source duck_twin
make twin ROLLOUT=rollout.jsonl          # same thing, fast replay, envelopes on stdout
```

Use `--source duck_twin` on the edge publisher so twin data stays separable from `duck_simulator` and `robotd.monitor` in every layer. When you replay faster than real time (`--no-realtime` or `--speed`), also pass `--event-time robot` to the edge publisher, so `captured_at` follows the rollout's own timeline and Gold windows and walk sessions come out right; `make twin` does this.

## Rollout format

JSON lines, one object per simulation step, in time order.

| Field | Required | Meaning |
|---|---|---|
| `t` | yes | simulation time in seconds, increasing every step |
| `joints` | yes | 15 joint angles in radians |
| `quat` | yes | trunk orientation `[w, x, y, z]` (MuJoCo order); it is normalised on read |
| `gyro` | yes | trunk angular velocity `[x, y, z]` in rad/s |
| `fallen` | no, default false | the fall flag; also sets `limp` |
| `targets` | no, default `joints` | 15 policy targets in radians |
| `velocities` | no | 15 joint velocities in rad/s; derived from consecutive `joints` when absent |
| `cmd` | no, default zeros | commanded `[vx, vy, vyaw]` |
| `position` | no, default zeros | trunk position `[x, y, z]` in metres |
| `yaw` | no | heading in radians; derived from `quat` when absent |

Joint order is the wire order from [DATA_CONTRACT.md](DATA_CONTRACT.md): left hip yaw, left hip roll, left hip pitch, left knee, left ankle, neck pitch, head pitch, head yaw, head roll, mouth, right hip yaw, right hip roll, right hip pitch, right knee, right ankle. If the rollout uses another order, pass it once with `--joint-order` as the 15 contract names in the rollout's order, comma separated.

The frames carry no `servo_status` or `currents_ma`, because a rigid body simulation has no servo temperatures, voltages or currents. The data contract allows both to be absent, so twin frames are valid and reach Gold; servo health tiles simply stay empty for twin data.

## Recording a rollout

Add a few lines to the script that already steps your trained policy in MuJoCo. A sketch with the official `mujoco` Python bindings (names in angle brackets are yours to fill in):

```python
import json

with open("rollout.jsonl", "w", encoding="utf-8") as f:
    for _ in range(<steps>):
        <apply the policy action>
        mujoco.mj_step(model, data)
        f.write(json.dumps({
            "t": round(float(data.time), 4),
            "joints": [float(data.joint(name).qpos[0]) for name in <model joint names in contract order>],
            "quat": [float(v) for v in data.qpos[3:7]],       # free joint orientation, w x y z
            "gyro": [float(v) for v in data.sensor("<gyro sensor name>").data],
            "fallen": bool(<your fall check>),
        }) + "\n")
```

Recording at the control rate (for example 50 Hz) keeps the file small; the publisher replays at the rollout's own pace unless you pass `--no-realtime` or `--speed`.

## Options

| Option | Default | Use |
|---|---|---|
| `--no-realtime` | realtime on | emit as fast as possible, for tests and backfills |
| `--speed 2` | 1 | replay faster or slower than recorded |
| `--loops 0` | 1 | repeat the rollout; 0 means forever. The robot clock keeps increasing across loops, so dedupe never drops a repeat as a duplicate |
| `--joint-order a,b,...` | contract order | map the rollout's joint order to the wire order |
| `--loop-hz 50` | 50 | control loop rate reported in each frame |

A step that cannot become a valid frame (wrong array length, time going backwards, bad JSON) stops the replay with its line number, instead of sending something the contract would reject.
