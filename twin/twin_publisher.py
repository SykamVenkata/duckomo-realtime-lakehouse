"""
Duckomo twin publisher: replays a recorded simulation rollout as robot.state frames.

The digital twin walks in MuJoCo. This script reads a rollout recorded from that walk
(one JSON object per simulation step, see docs/TWIN.md) and prints the same lines the
real robot prints with `robotctl monitor --json`, so the trained gait flows through the
unchanged edge publisher and the whole pipeline:

    python twin/twin_publisher.py rollout.jsonl --no-realtime \
        | python edge/edge_publisher.py --sink stdout --source duck_twin

Input step (required fields first):
    {"t": 0.02, "joints": [15 x rad], "quat": [w, x, y, z], "gyro": [x, y, z], "fallen": false,
     "targets": [15 x rad], "velocities": [15 x rad/s], "cmd": [vx, vy, vyaw],
     "position": [x, y, z], "yaw": rad}

Fields the simulation cannot know (servo temperatures, currents, voltages) are left out,
which the data contract allows. Missing velocities are derived from consecutive joints.
"""

import argparse
import json
import math
import sys
import time

JOINT_NAMES = [
    "left_hip_yaw",
    "left_hip_roll",
    "left_hip_pitch",
    "left_knee",
    "left_ankle",
    "neck_pitch",
    "head_pitch",
    "head_yaw",
    "head_roll",
    "mouth",
    "right_hip_yaw",
    "right_hip_roll",
    "right_hip_pitch",
    "right_knee",
    "right_ankle",
]
NUM_JOINTS = len(JOINT_NAMES)
HEAD_JOINTS = (5, 6, 7, 8)  # neck_pitch, head_pitch, head_yaw, head_roll


class RolloutError(ValueError):
    """A rollout step that cannot become a valid robot.state frame."""


def parse_joint_order(text):
    """Map a comma separated list of the rollout's joint names to wire indices."""
    if not text:
        return None
    names = [n.strip() for n in text.split(",") if n.strip()]
    unknown = [n for n in names if n not in JOINT_NAMES]
    if unknown or sorted(names) != sorted(JOINT_NAMES):
        raise RolloutError(
            f"--joint-order must list each of the {NUM_JOINTS} joint names exactly once; unknown: {unknown}"
        )
    return [names.index(n) for n in JOINT_NAMES]


def _reorder(values, order):
    return [values[i] for i in order] if order else list(values)


def _vector(step, key, length, line_no):
    v = step.get(key)
    if not (isinstance(v, list) and len(v) == length and all(isinstance(x, int | float) for x in v)):
        raise RolloutError(f"line {line_no}: '{key}' must be a list of {length} numbers")
    return [float(x) for x in v]


def roll_pitch_yaw(q):
    """Roll, pitch, yaw from a scalar first quaternion [w, x, y, z] (same formulas as normalize.py)."""
    w, x, y, z = q
    roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    pitch = math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x))))
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    return roll, pitch, yaw


class TwinFrames:
    """Turns rollout steps into robot.state messages, keeping the state needed between steps."""

    def __init__(self, joint_order=None, loop_hz=50.0):
        self.order = joint_order
        self.loop_hz = loop_hz
        self.prev_joints = None
        self.prev_t = None
        self.t_offset = 0.0  # grows when a rollout is replayed in a loop, so the robot clock never goes back

    def restart(self):
        """Call between loops of the same rollout."""
        if self.prev_t is not None:
            self.t_offset += self.prev_t + 1.0 / self.loop_hz
        self.prev_joints = None
        self.prev_t = None

    def frame(self, step, line_no=0):
        if not isinstance(step, dict):
            raise RolloutError(f"line {line_no}: step must be a JSON object")
        t = step.get("t")
        if not isinstance(t, int | float) or t < 0:
            raise RolloutError(f"line {line_no}: 't' must be a non negative number of seconds")
        joints = _reorder(_vector(step, "joints", NUM_JOINTS, line_no), self.order)
        quat = _vector(step, "quat", 4, line_no)
        gyro = _vector(step, "gyro", 3, line_no)
        fallen = step.get("fallen", False)
        if not isinstance(fallen, bool):
            raise RolloutError(f"line {line_no}: 'fallen' must be true or false")
        norm = math.sqrt(sum(c * c for c in quat))
        if norm == 0:
            raise RolloutError(f"line {line_no}: 'quat' must not be all zeros")
        quat = [c / norm for c in quat]

        targets = _reorder(_vector(step, "targets", NUM_JOINTS, line_no), self.order) if "targets" in step else joints
        if "velocities" in step:
            velocities = _reorder(_vector(step, "velocities", NUM_JOINTS, line_no), self.order)
        elif self.prev_joints is not None and t > self.prev_t:
            dt = t - self.prev_t
            velocities = [(a - b) / dt for a, b in zip(joints, self.prev_joints, strict=True)]
        else:
            velocities = [0.0] * NUM_JOINTS
        cmd = _vector(step, "cmd", 3, line_no) if "cmd" in step else [0.0, 0.0, 0.0]
        position = _vector(step, "position", 3, line_no) if "position" in step else [0.0, 0.0, 0.0]

        roll, pitch, yaw = roll_pitch_yaw(quat)
        if "yaw" in step:
            if not isinstance(step["yaw"], int | float):
                raise RolloutError(f"line {line_no}: 'yaw' must be a number")
            yaw = float(step["yaw"])
        robot_t = self.t_offset + float(t)
        if self.prev_t is not None and t <= self.prev_t:
            raise RolloutError(f"line {line_no}: 't' must increase from step to step")
        self.prev_joints, self.prev_t = joints, float(t)

        params = {
            "t": round(robot_t, 4),
            "t_ns": int(round(robot_t * 1e9)),
            "move": {"requested": cmd, "applied": cmd},
            "head": [round(joints[j], 4) for j in HEAD_JOINTS],
            "policy": "walk",
            "safety": {
                "fallen": fallen,
                "limp": fallen,
                "gravity": [
                    round(-math.sin(pitch), 4),
                    round(math.sin(roll) * math.cos(pitch), 4),
                    round(-math.cos(roll) * math.cos(pitch), 4),
                ],
                "gain": None,
            },
            "loop": {"hz": self.loop_hz, "missed": 0},
            "joints": [round(v, 4) for v in joints],
            "targets": [round(v, 4) for v in targets],
            "velocities": [round(v, 4) for v in velocities],
            "odom": {"position": [round(v, 4) for v in position], "yaw": round(yaw, 4)},
            "imu": {"gyro": [round(v, 4) for v in gyro], "quat": [round(v, 5) for v in quat]},
        }
        return {"jsonrpc": "2.0", "method": "robot.state", "params": params}


def read_steps(path):
    """Yield (line number, parsed step) from a JSON lines rollout, skipping blank lines."""
    with open(path, encoding="utf-8") as f:
        for line_no, raw in enumerate(f, start=1):
            if not raw.strip():
                continue
            try:
                yield line_no, json.loads(raw)
            except ValueError as exc:
                raise RolloutError(f"line {line_no}: not valid JSON ({exc.msg})") from None


def main(argv=None):
    p = argparse.ArgumentParser(description="Replay a MuJoCo rollout as robot.state frames (robotctl monitor --json)")
    p.add_argument("rollout", help="JSON lines file, one simulation step per line (see docs/TWIN.md)")
    p.add_argument("--speed", type=float, default=1.0, help="playback speed when realtime, 2 means twice as fast")
    p.add_argument("--loops", type=int, default=1, help="replay the rollout this many times, 0 means forever")
    p.add_argument("--joint-order", default="", help="comma separated joint names in the rollout's order")
    p.add_argument("--loop-hz", type=float, default=50.0, help="control loop rate to report in each frame")
    p.add_argument(
        "--realtime",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="sleep between frames by the rollout's own time steps (use --no-realtime for fast test data)",
    )
    args = p.parse_args(argv)

    try:
        order = parse_joint_order(args.joint_order)
    except RolloutError as exc:
        sys.stderr.write(f"[twin] {exc}\n")
        return 2
    twin = TwinFrames(joint_order=order, loop_hz=args.loop_hz)
    loop = 0
    try:
        while args.loops == 0 or loop < args.loops:
            if loop:
                twin.restart()
            last_t = None
            for line_no, step in read_steps(args.rollout):
                msg = twin.frame(step, line_no)
                if args.realtime and last_t is not None:
                    time.sleep(max(0.0, (step["t"] - last_t) / args.speed))
                last_t = step["t"]
                sys.stdout.write(json.dumps(msg, separators=(",", ":")) + "\n")
                sys.stdout.flush()
            loop += 1
    except RolloutError as exc:
        sys.stderr.write(f"[twin] {exc}\n")
        return 1
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
