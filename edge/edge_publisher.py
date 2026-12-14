"""
Duckomo edge publisher.

Reads robot.state lines on stdin (from `robotctl monitor --json` on the robot, or from
the simulator), wraps each frame in a Duckomo envelope and publishes it to MQTT,
or straight to a Kafka endpoint (local Kafka, Azure Event Hubs or a Microsoft Fabric
Eventstream custom endpoint) when the edge has direct internet access.

Envelope v1:
    {
      "envelope_version": "1",
      "device_id":   "duck-01",
      "seq":         1234,                      # per process, gap = lost on the edge
      "captured_at": "2026-12-21T18:04:05.123Z",  # wall clock when the line was read
      "source":      "robotd.monitor",
      "payload":     { ...the native JSON-RPC frame, untouched... }
    }

Store and forward: if the broker is unreachable, envelopes are appended to a local
spool file and replayed in order once the connection is back, so a WiFi drop never
loses data. Replayed events arrive late, which the pipeline flags and handles.

Lines that are not valid JSON are still forwarded (payload_raw) so Bronze can keep them.
"""

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

ENVELOPE_VERSION = "1"
# The edge publisher runs on the robot's own Python, which may be older than the 3.12 used
# elsewhere, so it sticks to the standard library and Python 3.8 syntax.
UTC = timezone.utc  # noqa: UP017


def utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RobotClockTime:
    """captured_at from the robot clock, for replays and backfills (--event-time robot).

    When recorded or simulated frames are pushed through faster than real time, wall clock
    capture times squeeze an hour of frames into seconds, and every time window in Gold
    collapses. This anchors the first frame's robot clock to the wall clock and stamps each
    later frame by how far its robot clock has moved, so captured_at spacing matches the
    robot's own timeline. Lines with no robot clock reuse the last stamp.
    """

    def __init__(self, now=None):
        self.now = now or (lambda: datetime.now(UTC))
        self.anchor = None  # (wall time, robot t_ns) of the first frame
        self.last = None

    def __call__(self, line):
        t_ns = None
        try:
            msg = json.loads(line)
            t_ns = msg["params"]["t_ns"] if isinstance(msg, dict) else None
        except (ValueError, KeyError, TypeError):
            pass
        if isinstance(t_ns, int) and not isinstance(t_ns, bool):
            if self.anchor is None:
                self.anchor = (self.now(), t_ns)
            wall, t0 = self.anchor
            self.last = wall + timedelta(microseconds=(t_ns - t0) // 1000)
        elif self.last is None:
            self.last = self.now()
        return self.last.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def make_envelope(line, device_id, seq, source="robotd.monitor", captured_at=None):
    """Wrap one raw line. Invalid JSON is kept as payload_raw instead of being dropped."""
    env = {
        "envelope_version": ENVELOPE_VERSION,
        "device_id": device_id,
        "seq": seq,
        "captured_at": captured_at or utc_now(),
        "source": source,
    }
    try:
        env["payload"] = json.loads(line)
    except ValueError:
        env["payload_raw"] = line
    return env


class StdoutSink:
    def publish(self, env):
        sys.stdout.write(json.dumps(env, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def close(self):
        pass


class MqttSink:
    """MQTT publisher with an on-disk spool for store and forward."""

    def __init__(self, host, port, topic, spool_path):
        import paho.mqtt.client as mqtt  # imported lazily so tests and stdout mode need no packages

        self.topic = topic
        self.spool_path = spool_path
        self.connected = threading.Event()
        self.lock = threading.Lock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"edge-{os.getpid()}")
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.connect_async(host, port, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if not reason_code.is_failure:
            self.connected.set()
            log("connected to broker, replaying spool if any")
            self._flush_spool()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected.clear()
        log(f"broker disconnected ({reason_code}), spooling to {self.spool_path}")

    def _flush_spool(self):
        with self.lock:
            if not os.path.exists(self.spool_path):
                return
            with open(self.spool_path, encoding="utf-8") as f:
                pending = f.readlines()
            os.remove(self.spool_path)
        for line in pending:
            self.client.publish(self.topic, line.strip(), qos=1)
        log(f"replayed {len(pending)} spooled envelopes")

    def publish(self, env):
        data = json.dumps(env, separators=(",", ":"))
        if self.connected.is_set():
            info = self.client.publish(self.topic, data, qos=1)
            if info.rc == 0:
                return
        with self.lock, open(self.spool_path, "a", encoding="utf-8") as f:
            f.write(data + "\n")

    def close(self):
        time.sleep(0.5)
        self.client.loop_stop()
        self.client.disconnect()


def kafka_config(bootstrap, connection_string=None):
    """kafka-python producer settings (keys and values are sent as bytes). A connection string switches on
    Event Hubs / Fabric SASL auth."""
    config = {
        "bootstrap_servers": bootstrap,
        "acks": "all",
        "linger_ms": 20,
    }
    if connection_string:
        config.update(
            {
                "security_protocol": "SASL_SSL",
                "sasl_mechanism": "PLAIN",
                "sasl_plain_username": "$ConnectionString",
                "sasl_plain_password": connection_string,
            }
        )
    return config


class KafkaSink:
    """Kafka publisher (local Kafka, Event Hubs or Fabric Eventstream) with the same on-disk spool.

    Envelopes are keyed by device_id so each robot's events stay ordered within a partition.
    If a send fails, the envelope goes to the spool and is replayed before the next live send.
    """

    def __init__(self, bootstrap, topic, spool_path, connection_string=None):
        from kafka import KafkaProducer  # imported lazily so tests and stdout mode need no packages

        self.topic = topic
        self.spool_path = spool_path
        self.producer = KafkaProducer(**kafka_config(bootstrap, connection_string))
        self.sent = 0
        log(f"kafka sink ready, topic {topic}")

    def _send(self, key, data):
        self.producer.send(self.topic, key=key.encode("utf-8"), value=data.encode("utf-8")).get(timeout=10)

    def _flush_spool(self):
        if not os.path.exists(self.spool_path):
            return
        with open(self.spool_path, encoding="utf-8") as f:
            pending = [line.strip() for line in f if line.strip()]
        for line in pending:
            self._send(json.loads(line).get("device_id", "unknown"), line)
        os.remove(self.spool_path)
        log(f"replayed {len(pending)} spooled envelopes")

    def publish(self, env):
        data = json.dumps(env, separators=(",", ":"))
        try:
            self._flush_spool()
            self._send(env["device_id"], data)
            self.sent += 1
            if self.sent % 100 == 0:
                log(f"sent {self.sent} envelopes")
        except Exception as exc:  # any send failure means spool and retry later
            log(f"send failed ({type(exc).__name__}), spooling to {self.spool_path}")
            with open(self.spool_path, "a", encoding="utf-8") as f:
                f.write(data + "\n")

    def close(self):
        self.producer.flush(timeout=10)
        self.producer.close()


def load_env_file(path):
    """Read KEY=VALUE lines into os.environ without overriding variables already set. No extra packages."""
    if not path or not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def log(msg):
    sys.stderr.write(f"[edge] {msg}\n")
    sys.stderr.flush()


def main():
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file", default=None)
    known, _ = pre.parse_known_args()
    load_env_file(known.env_file)

    p = argparse.ArgumentParser(description="Duckomo edge publisher")
    p.add_argument("--env-file", default=None, help="optional .env file with KAFKA_* and EVENTHUB_* settings")
    p.add_argument("--device-id", default=os.getenv("DEVICE_ID", "duck-01"))
    p.add_argument("--sink", choices=["stdout", "mqtt", "kafka"], default=os.getenv("EDGE_SINK", "stdout"))
    p.add_argument("--kafka-bootstrap", default=os.getenv("KAFKA_BOOTSTRAP", "localhost:9092"))
    p.add_argument("--kafka-topic", default=os.getenv("KAFKA_TOPIC", "robot.telemetry.raw"))
    p.add_argument("--mqtt-host", default=os.getenv("MQTT_HOST", "localhost"))
    p.add_argument("--mqtt-port", type=int, default=int(os.getenv("MQTT_PORT", "1883")))
    p.add_argument("--topic-prefix", default=os.getenv("MQTT_TOPIC_PREFIX", "robostream"))
    p.add_argument(
        "--spool", default=os.getenv("EDGE_SPOOL", os.path.join(tempfile.gettempdir(), "robostream-spool.jsonl"))
    )
    p.add_argument("--source", default=os.getenv("EDGE_SOURCE", "robotd.monitor"))
    p.add_argument(
        "--event-time",
        choices=["wall", "robot"],
        default=os.getenv("EDGE_EVENT_TIME", "wall"),
        help="captured_at from the wall clock (live robot, default) or the robot clock (replays and backfills)",
    )
    args = p.parse_args()
    stamp = RobotClockTime() if args.event_time == "robot" else (lambda _line: None)

    if args.sink == "mqtt":
        topic = f"{args.topic_prefix}/{args.device_id}/state"
        sink = MqttSink(args.mqtt_host, args.mqtt_port, topic, args.spool)
    elif args.sink == "kafka":
        sink = KafkaSink(
            args.kafka_bootstrap,
            args.kafka_topic,
            args.spool,
            connection_string=os.getenv("EVENTHUB_CONNECTION_STRING") or None,
        )
    else:
        sink = StdoutSink()

    seq = 0
    try:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            seq += 1
            sink.publish(make_envelope(raw, args.device_id, seq, source=args.source, captured_at=stamp(raw)))
    except KeyboardInterrupt:
        pass
    finally:
        sink.close()


if __name__ == "__main__":
    main()
