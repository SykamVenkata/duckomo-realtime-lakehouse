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


STRIDE_HZ = 1.5  # one full stride (a left step and a right step) per cycle
STANCE_FRACTION = 0.6  # share of the stride each foot is on the ground; both feet down twice per stride
GAIT_RAMP_S = 0.4  # seconds to blend from standing into a full stride and back
TRUNK_ROLL_AMPLITUDE = 0.06  # radians, the trunk sways over the foot that is on the ground
TRUNK_PITCH_AMPLITUDE = 0.012  # radians, the trunk nods once per step
TURN_HIP_YAW = 0.15  # radians, hip yaw offset while turning
WALK_CROUCH = (0.15, 0.3, 0.15)  # radians of hip flexion, knee bend and ankle flexion held while walking


def leg_pose(u):
    """Leg joint angles (hip yaw, hip roll, hip pitch, knee, ankle) at stride fraction u in [0, 1).

    Stance runs from u = 0 to STANCE_FRACTION: the foot is planted, the hip extends from flexed
    (negative, leg forward) to extended (positive, leg behind) and the knee gives a little under
    the load. Swing runs from STANCE_FRACTION to 1: the hip flexes to bring the leg forward, the
    knee folds to lift the foot and the ankle lifts the toe. Every joint is continuous at both
    phase boundaries, so a walk has no jumps in position.
    """
    a_yaw, a_roll, a_hip, a_knee, a_ankle = LEG_AMPLITUDE
    if u < STANCE_FRACTION:
        s = u / STANCE_FRACTION
        hip = -a_hip * math.cos(math.pi * s)
        knee = 0.2 * a_knee * math.sin(math.pi * s)
    else:
        s = (u - STANCE_FRACTION) / (1.0 - STANCE_FRACTION)
        hip = a_hip * math.cos(math.pi * s)
        knee = a_knee * math.sin(math.pi * s)
    ankle = -a_ankle * knee / a_knee
    roll = a_roll * math.sin(2 * math.pi * u)
    yaw = a_yaw * math.sin(2 * math.pi * u)
    # Walk in a slight crouch; hip and ankle share the knee bend so the foot stays level.
    hip -= WALK_CROUCH[0]
    knee += WALK_CROUCH[1]
    ankle -= WALK_CROUCH[2]
    return [yaw, roll, hip, knee, ankle]


class GaitCycle:
    """Periodic walking pattern for both legs and the matching trunk motion.

    The phase only advances while the duck steps, so a walk that stops and starts again picks up
    where it left off instead of jumping. The left leg runs at the phase and the right leg half a
    stride later, so the two legs alternate and never swing together. The weight blends the
    pattern in and out over GAIT_RAMP_S, so starting and stopping are smooth too.
    """

    def __init__(self):
        self.phase = 0.0  # stride fraction of the left leg, in [0, 1)
        self.weight = 0.0  # 0 standing still, 1 full stride

    def advance(self, dt, stepping):
        step = dt / GAIT_RAMP_S
        self.weight = min(1.0, self.weight + step) if stepping else max(0.0, self.weight - step)
        if self.weight > 0.0:
            self.phase = (self.phase + STRIDE_HZ * dt) % 1.0

    def stop(self):
        """Drop the pattern at once, as when the duck falls and the policy goes limp."""
        self.weight = 0.0

    def leg_targets(self):
        """Ten leg targets: the left leg then the right leg, in wire order."""
        left = leg_pose(self.phase)
        right = leg_pose((self.phase + 0.5) % 1.0)
        return [self.weight * v for v in left + right]

    def trunk(self):
        """Trunk roll and pitch offsets (radians) and their rates (radians per second).

        Roll follows the left hip roll: the trunk sways over each stance foot once per stride.
        Pitch nods twice per stride, once per step, at the double support moments.
        """
        w = 2 * math.pi * self.phase
        omega = 2 * math.pi * STRIDE_HZ
        roll = self.weight * TRUNK_ROLL_AMPLITUDE * math.sin(w)
        pitch = self.weight * TRUNK_PITCH_AMPLITUDE * math.cos(2 * w)
        roll_rate = self.weight * TRUNK_ROLL_AMPLITUDE * omega * math.cos(w)
        pitch_rate = -self.weight * TRUNK_PITCH_AMPLITUDE * 2 * omega * math.sin(2 * w)
        return roll, pitch, roll_rate, pitch_rate


class WonderDuckSim:
    def __init__(self, seed=None, fault_rate=0.002):
        self.rng = random.Random(seed)
        self.fault_rate = fault_rate
        self.state = "idle"
        self.t = 0.0
        self.t0_ns = time.monotonic_ns()
        self.battery_v = 8.4  # 2S LiPo, full
        self.temps = [31.0 + self.rng.uniform(-1, 1) for _ in range(NUM_JOINTS)]
        self.wear = [1.0] * NUM_JOINTS
        self.wear[JOINT_NAMES.index("left_knee")] = 3.5  # a worn servo that runs hot
        self.gait = GaitCycle()
        self.prev_positions = [0.0] * NUM_JOINTS
        self.missed = 0
        self.x = self.y = self.yaw = 0.0
        self.roll = self.pitch = 0.0

    def _next_state(self):
        r, acc = self.rng.random(), 0.0
        for nxt, p in STATES[self.state].items():
            acc += p
            if r <= acc:
                return nxt
        return self.state

    def _targets(self, dt):
        if self.state == "fallen":
            self.gait.stop()  # policy goes limp-ish
        else:
            self.gait.advance(dt, stepping=self.state in ("walking", "turning"))
        gait = self.gait.leg_targets()
        targets = [0.0] * NUM_JOINTS
        for side, joints in ((0, LEFT_LEG), (5, RIGHT_LEG)):
            for k, j in enumerate(joints):
                targets[j] = gait[side + k]
                if self.state == "turning" and k == 0:
                    targets[j] += TURN_HIP_YAW
                elif self.state == "sitting":
                    targets[j] += SIT_POSE[k]
        for j in HEAD:
            targets[j] = 0.25 * math.sin(self.t * 0.5 + j) if self.state != "fallen" else 0.0
        return targets

    def frame(self, dt):
        self.t += dt
        self.state = self._next_state()
        moving = self.state in ("walking", "turning", "recovering")
        targets = self._targets(dt)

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
        self.battery_v -= (0.0006 if moving else 0.00015) * dt
        if self.battery_v < 6.8:
            self.battery_v = 8.4
        for j in range(NUM_JOINTS):
            load = min(100.0, abs(positions[j]) / 1.6 * (70 if moving else 20) + self.rng.gauss(0, 2))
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
            # The gait sets the stepping sway; standing still keeps a small postural wobble.
            self.roll = self.gait.trunk()[0] + 0.008 * math.sin(self.t * 2 * math.pi * 0.3) + self.rng.gauss(0, 0.004)
            self.pitch = (0.03 if self.state == "walking" else 0.0) + self.rng.gauss(0, 0.005)

        # Commands and odometry.
        vx = 0.12 if self.state == "walking" else (0.04 if self.state == "turning" else 0.0)
        vyaw = 0.5 if self.state == "turning" else 0.0
        self.yaw = (self.yaw + vyaw * dt + math.pi) % (2 * math.pi) - math.pi
        self.x += vx * math.cos(self.yaw) * dt
        self.y += vx * math.sin(self.yaw) * dt

        # The trunk nods with each step on top of the lean set above; the gyro sees both gait rates.
        _, gait_pitch, gait_roll_rate, gait_pitch_rate = self.gait.trunk()
        self.pitch += gait_pitch
        gyro = [
            round(gait_roll_rate + self.rng.gauss(0, 0.02), 4),
            round(gait_pitch_rate + self.rng.gauss(0, 0.02), 4),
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
        "--realtime",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="sleep between frames (use --no-realtime for fast test data)",
    )
    args = p.parse_args()

    sim = WonderDuckSim(seed=args.seed, fault_rate=args.fault_rate)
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
