"""
Duckomo WonderDuck simulator.

Emits the same lines as the robot's own runtime command:

    robotctl monitor --json

Each line is a JSON-RPC 2.0 notification with method "robot.state" whose params
follow the RobotState structure in Hiwonder/wonderduck (duck-ipc-proto). Because
the format matches, the edge publisher and everything downstream cannot tell the
simulator from the real robot:

    python simulator/duck_simulator.py | python edge/edge_publisher.py      # simulated
    robotctl monitor --json            | python edge/edge_publisher.py      # real robot

The simulator also injects the problems real hardware produces (missing IMU block,
impossible servo readings, repeated frames, truncated lines) so the pipeline has
something to handle.

Scenarios (--scenario) pin the duck to one situation so a Gold alert or a dashboard tile
can be shown on demand, and the same --seed gives the same frames every run:

    mixed          random walk between idle, walking, turning, sitting and falls (default)
    idle           standing still
    walk           walking straight ahead
    turn           turning on the spot while stepping
    slope          walking up a slope: trunk pitched forward and heavier leg loads
    fall           a fixed cycle of walking, falling, recovering and standing (FALL_DETECTED)
    low_battery    walking on a nearly flat battery that drains fast (LOW_VOLTAGE)
    overheat_knee  walking with a hot, worn left knee (SERVO_OVERHEAT)
"""

import argparse
import json
import math
import random
import sys
import time

# Joint order on the wire, from duck-ipc-proto JOINT_NAMES.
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
LEFT_LEG = range(0, 5)
HEAD = range(5, 10)
RIGHT_LEG = range(10, 15)

CONTROL_LOOP_HZ = 50.0

# Walking amplitude per leg joint (radians): hip yaw, hip roll, hip pitch, knee, ankle.
LEG_AMPLITUDE = [0.05, 0.07, 0.40, 0.60, 0.35]
SIT_POSE = [0.0, 0.0, -1.0, 1.6, -0.6]

STATES = {
    "idle": {"idle": 0.95, "walking": 0.03, "turning": 0.01, "sitting": 0.01},
    "walking": {"walking": 0.97, "idle": 0.015, "turning": 0.01, "fallen": 0.005},
    "turning": {"turning": 0.90, "walking": 0.07, "idle": 0.02, "fallen": 0.01},
    "sitting": {"sitting": 0.97, "idle": 0.03},
    "fallen": {"fallen": 0.80, "recovering": 0.20},
    "recovering": {"recovering": 0.85, "idle": 0.15},
}


SCENARIOS = ("mixed", "idle", "walk", "turn", "slope", "fall", "low_battery", "overheat_knee")

# State the duck is held in for each fixed scenario. "mixed" uses the STATES chain and "fall" the cycle below.
SCENARIO_STATE = {
    "idle": "idle",
    "walk": "walking",
    "turn": "turning",
    "slope": "walking",
    "low_battery": "walking",
    "overheat_knee": "walking",
}

# The fall scenario repeats this cycle: (state, seconds).
FALL_CYCLE = (("walking", 5.0), ("fallen", 2.0), ("recovering", 2.0), ("idle", 1.0))

SLOPE_PITCH_RAD = 0.15  # about 8.6 degrees, nose up the hill
SLOPE_LOAD_FACTOR = 1.4  # legs work harder going uphill

LOW_BATTERY_START_V = 7.3  # a little above the 7.0 V warning level
LOW_BATTERY_DRAIN_FACTOR = 10.0  # drains ten times faster than normal so the warning comes within a minute
LOW_BATTERY_FLOOR_V = 6.4  # 2S LiPo cut off; in this scenario the battery is not swapped

OVERHEAT_KNEE_START_C = 58.0  # left knee starts hot and crosses 65 C after about half a minute of walking


def quat_from_euler(roll, pitch, yaw):
    """Scalar first quaternion [w, x, y, z] from roll, pitch, yaw in radians."""
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return [
        cr * cp * cy + sr * sp * sy,
        sr * cp * cy - cr * sp * sy,
        cr * sp * cy + sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
    ]


class WonderDuckSim:
    def __init__(self, seed=None, fault_rate=0.002, scenario="mixed"):
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {scenario!r}, choose one of {', '.join(SCENARIOS)}")
        self.rng = random.Random(seed)
        self.fault_rate = fault_rate
        self.scenario = scenario
        self.state = SCENARIO_STATE.get(scenario, "idle")
        self.t = 0.0
        self.t0_ns = time.monotonic_ns()
        self.battery_v = 8.4  # 2S LiPo, full
        self.temps = [31.0 + self.rng.uniform(-1, 1) for _ in range(NUM_JOINTS)]
        self.wear = [1.0] * NUM_JOINTS
        self.wear[JOINT_NAMES.index("left_knee")] = 3.5  # a worn servo that runs hot
        self.prev_positions = [0.0] * NUM_JOINTS
        self.missed = 0
        self.x = self.y = self.yaw = 0.0
        self.roll = self.pitch = 0.0
        if scenario == "low_battery":
            self.battery_v = LOW_BATTERY_START_V
        if scenario == "overheat_knee":
            self.temps[JOINT_NAMES.index("left_knee")] = OVERHEAT_KNEE_START_C

    def _next_state(self):
        if self.scenario == "mixed":
            return self._next_mixed_state()
        if self.scenario == "fall":
            # Rounded so float drift in the summed clock cannot shift a state change by a tick.
            cycle_t = round(self.t, 6) % sum(seconds for _, seconds in FALL_CYCLE)
            for state, seconds in FALL_CYCLE:
                if cycle_t < seconds:
                    return state
                cycle_t -= seconds
            return FALL_CYCLE[-1][0]
        return SCENARIO_STATE[self.scenario]

    def _next_mixed_state(self):
        r, acc = self.rng.random(), 0.0
        for nxt, p in STATES[self.state].items():
            acc += p
            if r <= acc:
                return nxt
        return self.state

    def _targets(self):
        phase = self.t * 2 * math.pi * 1.5  # 1.5 Hz step cycle
        targets = [0.0] * NUM_JOINTS
        for side, joints in ((0.0, LEFT_LEG), (math.pi, RIGHT_LEG)):
            for k, j in enumerate(joints):
                if self.state in ("walking", "turning"):
                    targets[j] = LEG_AMPLITUDE[k] * math.sin(phase + side)
                    if self.state == "turning" and k == 0:
                        targets[j] += 0.15
                elif self.state == "sitting":
                    targets[j] = SIT_POSE[k]
                elif self.state == "fallen":
                    targets[j] = 0.0  # policy goes limp-ish
        for j in HEAD:
            targets[j] = 0.25 * math.sin(self.t * 0.5 + j) if self.state != "fallen" else 0.0
        return targets

    def frame(self, dt):
        self.t += dt
        self.state = self._next_state()
        moving = self.state in ("walking", "turning", "recovering")
        targets = self._targets()

        # Measured positions track the targets with a little error; a fallen robot flails.
        if self.state == "fallen":
            positions = [self.rng.uniform(-1.2, 1.2) for _ in range(NUM_JOINTS)]
        else:
            positions = [tg + self.rng.gauss(0, 0.01) for tg in targets]
        velocities = [(p - q) / dt for p, q in zip(positions, self.prev_positions, strict=False)]
        self.prev_positions = positions

        # Load, current and temperature. Current follows the runtime's own rule: |load| * 10 mA.
        servo_status, currents = [], []
        # Roughly 40 minutes of walking from full (8.4 V) to the 7.0 V warning level.
        # Below 6.8 V the simulated battery is swapped for a charged one, like you would do on the bench.
        drain = (0.0006 if moving else 0.00015) * dt
        if self.scenario == "low_battery":
            self.battery_v = max(LOW_BATTERY_FLOOR_V, self.battery_v - drain * LOW_BATTERY_DRAIN_FACTOR)
        else:
            self.battery_v -= drain
            if self.battery_v < 6.8:
                self.battery_v = 8.4
        load_gain = (70 if moving else 20) * (SLOPE_LOAD_FACTOR if self.scenario == "slope" else 1.0)
        for j in range(NUM_JOINTS):
            load = min(100.0, abs(positions[j]) / 1.6 * load_gain + self.rng.gauss(0, 2))
            load = math.copysign(abs(load), velocities[j] if velocities[j] else 1.0)
            heat = abs(load) / 100.0 * 0.15 * self.wear[j]
            self.temps[j] += (heat - (self.temps[j] - 30.0) * 0.002) * dt * 10
            currents.append(round(abs(load) * 10.0, 1))
            servo_status.append(
                {
                    "raw": int(2048 + positions[j] / (2 * math.pi) * 4096) & 0xFFFF,
                    "load_percent": round(load, 1),
                    "voltage": round(self.battery_v - self.rng.uniform(0, 0.05), 2),
                    "temperature": round(self.temps[j]),
                    "packet_status": 0,
                    "register_status": 0,
                    "moving": abs(velocities[j]) > 0.05,
                }
            )

        # Trunk orientation.
        if self.state == "fallen":
            self.roll = math.copysign(self.rng.uniform(1.2, 1.57), self.roll or 1.0)
            self.pitch = self.rng.uniform(-0.4, 0.4)
        else:
            sway = 0.06 if moving else 0.008
            self.roll = sway * math.sin(self.t * 2 * math.pi * 1.5) + self.rng.gauss(0, 0.004)
            self.pitch = (0.03 if self.state == "walking" else 0.0) + self.rng.gauss(0, 0.005)
            if self.scenario == "slope":
                self.pitch += SLOPE_PITCH_RAD

        # Commands and odometry.
        vx = 0.12 if self.state == "walking" else (0.04 if self.state == "turning" else 0.0)
        vyaw = 0.5 if self.state == "turning" else 0.0
        self.yaw = (self.yaw + vyaw * dt + math.pi) % (2 * math.pi) - math.pi
        self.x += vx * math.cos(self.yaw) * dt
        self.y += vx * math.sin(self.yaw) * dt

        gyro = [
            round(self.rng.gauss(0, 0.02), 4),
            round(self.rng.gauss(0, 0.02), 4),
            round(vyaw + self.rng.gauss(0, 0.01), 4),
        ]
        quat = [round(v, 5) for v in quat_from_euler(self.roll, self.pitch, self.yaw)]
        gravity = [
            round(-math.sin(self.pitch), 4),
            round(math.sin(self.roll) * math.cos(self.pitch), 4),
            round(-math.cos(self.roll) * math.cos(self.pitch), 4),
        ]

        if self.rng.random() < 0.01:
            self.missed += 1
        loop_hz = CONTROL_LOOP_HZ - self.rng.uniform(0, 0.6)

        params = {
            "t": round(self.t, 3),
            "t_ns": self.t0_ns + int(self.t * 1e9),
            "move": {"requested": [vx, 0.0, vyaw], "applied": [vx, 0.0, vyaw]},
            "head": [round(targets[j], 4) for j in (5, 6, 7, 8)],
            "policy": "walk" if self.state != "sitting" else "sit",
            "safety": {
                "fallen": self.state == "fallen",
                "limp": self.state == "fallen",
                "gravity": gravity,
                "gain": None,
            },
            "loop": {"hz": round(loop_hz, 2), "missed": self.missed},
            "joints": [round(p, 4) for p in positions],
            "targets": [round(t, 4) for t in targets],
            "velocities": [round(v, 4) for v in velocities],
            "currents_ma": currents,
            "servo_status": servo_status,
            "odom": {"position": [round(self.x, 4), round(self.y, 4), 0.0], "yaw": round(self.yaw, 4)},
            "imu": {"gyro": gyro, "quat": quat},
        }
        return {"jsonrpc": "2.0", "method": "robot.state", "params": params}

    def lines(self, dt):
        """Yield output lines for one tick, with occasional realistic faults."""
        frame = self.frame(dt)
        r = self.rng.random()
        f = self.fault_rate
        if r < f:
            frame["params"].pop("imu")  # IMU block missing
        elif r < 2 * f:
            j = self.rng.randrange(NUM_JOINTS)
            frame["params"]["servo_status"][j]["temperature"] = 255  # impossible reading
        line = json.dumps(frame, separators=(",", ":"))
        if f * 2 <= r < f * 3:
            return [line, line]  # repeated frame
        if f * 3 <= r < f * 4:
            return [line[: len(line) // 2]]  # truncated line
        return [line]


def main():
    p = argparse.ArgumentParser(description="WonderDuck robot.state simulator (robotctl monitor --json format)")
    p.add_argument("--hz", type=float, default=10.0, help="frames per second")
    p.add_argument("--count", type=int, default=0, help="0 means run forever")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--fault-rate", type=float, default=0.002)
    p.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="mixed",
        help="hold the duck in one situation (see the module docstring); mixed is the random default",
    )
    p.add_argument(
        "--realtime",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="sleep between frames (use --no-realtime for fast test data)",
    )
    args = p.parse_args()

    sim = WonderDuckSim(seed=args.seed, fault_rate=args.fault_rate, scenario=args.scenario)
    dt = 1.0 / args.hz
    sent = 0
    try:
        while args.count == 0 or sent < args.count:
            for line in sim.lines(dt):
                sys.stdout.write(line + "\n")
            sys.stdout.flush()
            sent += 1
            if args.realtime:
                time.sleep(dt)
    except (KeyboardInterrupt, BrokenPipeError):
        pass


if __name__ == "__main__":
    main()
