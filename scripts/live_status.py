"""
Build the public live status for https://duckomo.com from one hourly pipeline run.

The live-status workflow runs the same seeded simulator to Bronze to Silver path as UAT
(scripts/uat.sh), then calls this script. It reads the UAT report, the Bronze envelopes and
a few facts about the repository, and writes two small JSON files that the site reads:

    status.json   the latest run: pipeline gates, data quality, simulated telemetry, shipping
    history.json  the last 48 runs, one compact entry each, for the health strip

Every number comes from that run or from the GitHub API. Nothing is typed in by hand.
Telemetry is simulated until the real robot streams, and the output says so.

    python scripts/live_status.py --report uat-report/report.json --bronze uat/bronze.jsonl \
        --elapsed 61.2 --tests 182 --history-in prev-history.json --out-dir live
"""

import argparse
import datetime as dt
import json
import math
import os
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "qa"))
from frame_contract import check_envelope  # noqa: E402

HISTORY_KEEP = 48
API = "https://api.github.com"


def load_json(path, default=None):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def telemetry(bronze_path):
    """Summarise robot telemetry from clean Bronze frames only, the same frames Gold uses.

    Frames with quality issues or contract violations, and repeated frames, are skipped.
    """
    out = {
        "frames": 0,
        "min_supply_v": None,
        "max_servo_c": None,
        "max_tilt_deg": None,
        "falls": 0,
        "missed_ticks": 0,
        "avg_loop_hz": None,
        "distance_m": 0.0,
    }
    if not bronze_path or not os.path.exists(bronze_path):
        return out
    hz_sum = hz_n = 0
    was_fallen = False
    last_pos = None
    last_missed = None
    seen = set()
    with open(bronze_path, encoding="utf-8") as f:
        for line in f:
            try:
                env = json.loads(line)
            except ValueError:
                continue
            quality, violations = check_envelope(env)
            if quality or violations:
                continue
            try:
                p = env["payload"]["params"]
                key = (env.get("device_id"), p["t_ns"])
                if key in seen:
                    continue
                seen.add(key)
                status = p["servo_status"]
                volts = [s["voltage"] for s in status if isinstance(s.get("voltage"), (int, float))]
                temps = [s["temperature"] for s in status if isinstance(s.get("temperature"), (int, float))]
                gz = float(p["safety"]["gravity"][2])
                fallen = bool(p["safety"]["fallen"])
                hz = float(p["loop"]["hz"])
                missed = int(p["loop"]["missed"])
                pos = p["odom"]["position"]
            except (ValueError, KeyError, TypeError, IndexError):
                continue
            out["frames"] += 1
            if volts:
                v = min(volts)
                out["min_supply_v"] = v if out["min_supply_v"] is None else min(out["min_supply_v"], v)
            if temps:
                t = max(temps)
                out["max_servo_c"] = t if out["max_servo_c"] is None else max(out["max_servo_c"], t)
            tilt = math.degrees(math.acos(max(-1.0, min(1.0, -gz))))
            out["max_tilt_deg"] = tilt if out["max_tilt_deg"] is None else max(out["max_tilt_deg"], tilt)
            if fallen and not was_fallen:
                out["falls"] += 1
            was_fallen = fallen
            if 0 < hz < 1000:
                hz_sum += hz
                hz_n += 1
            if last_missed is not None and missed > last_missed:
                out["missed_ticks"] += missed - last_missed
            last_missed = missed
            if last_pos is not None:
                step = math.dist(last_pos[:2], pos[:2])
                if step < 1.0:  # ignore resets and corrupted positions
                    out["distance_m"] += step
            last_pos = pos
    if hz_n:
        out["avg_loop_hz"] = round(hz_sum / hz_n, 2)
    if out["max_tilt_deg"] is not None:
        out["max_tilt_deg"] = round(out["max_tilt_deg"], 1)
    out["distance_m"] = round(out["distance_m"], 1)
    return out


def gh(path, token):
    req = urllib.request.Request(API + path, headers={"Accept": "application/vnd.github+json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def shipping(repo, token, now):
    """Repository facts for the shipping tile. Any API failure leaves that field empty."""
    out = {}
    week_ago = (now - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    q = urllib.parse.quote(f"repo:{repo} is:pr is:merged merged:>={week_ago}")
    calls = {
        "merged_prs_7d": lambda: gh(f"/search/issues?q={q}&per_page=1", token)["total_count"],
        "merged_prs_total": lambda: gh(
            f"/search/issues?q={urllib.parse.quote(f'repo:{repo} is:pr is:merged')}&per_page=1", token
        )["total_count"],
        "open_prs": lambda: gh(
            f"/search/issues?q={urllib.parse.quote(f'repo:{repo} is:pr is:open')}&per_page=1", token
        )["total_count"],
        "stars": lambda: gh(f"/repos/{repo}", token)["stargazers_count"],
    }
    for key, fn in calls.items():
        try:
            out[key] = fn()
        except Exception as e:  # noqa: BLE001 - a missing tile is better than a failed run
            sys.stderr.write(f"[live] {key}: {e}\n")
    try:
        rel = gh(f"/repos/{repo}/releases/latest", token)
        out["latest_release"] = {"tag": rel["tag_name"], "date": rel["published_at"][:10], "url": rel["html_url"]}
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[live] release: {e}\n")
    try:
        c = gh(f"/repos/{repo}/commits/main", token)
        out["last_commit"] = {
            "sha": c["sha"][:7],
            "date": c["commit"]["committer"]["date"],
            "message": c["commit"]["message"].splitlines()[0][:90],
            "url": c["html_url"],
        }
        runs = gh(f"/repos/{repo}/commits/{c['sha']}/check-runs?per_page=50", token)["check_runs"]
        done = [r for r in runs if r["status"] == "completed"]
        out["main_checks"] = {
            "passed": sum(r["conclusion"] in ("success", "skipped", "neutral") for r in done),
            "total": len(done),
        }
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[live] commit: {e}\n")
    return out


def build(report, tel, elapsed, tests, ship, now, run_url):
    run = report.get("run", {}) if report else {}
    bronze = report.get("bronze", {}) if report else {}
    silver = (report or {}).get("silver") or {}
    gates = (report or {}).get("gates", [])
    frames = run.get("frames") or 0
    lines = bronze.get("lines") or 0
    clean = bronze.get("clean_frames") or 0
    issues = bronze.get("quality_issues") or {}
    ok = bool(report) and report.get("result") == "pass"
    return {
        "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "simulated",
        "note": (
            "Hourly seeded simulator run through the Bronze, Silver and Gold code. "
            "Telemetry is simulated until the real robot streams."
        ),
        "run": {
            "ok": ok,
            "url": run_url,
            "seed": run.get("seed"),
            "frames": frames,
            "sim_minutes": round(frames / (run.get("hz") or 10) / 60, 1),
            "elapsed_s": round(elapsed, 1) if elapsed else None,
            "frames_per_s": round(frames / elapsed) if elapsed else None,
            "gates_passed": sum(1 for g in gates if g.get("passed")),
            "gates_total": len(gates),
            "gates": [{"name": g.get("name"), "passed": g.get("passed")} for g in gates],
        },
        "quality": {
            "bronze_lines": lines,
            "clean_frames": clean,
            "pass_rate": round(100 * clean / lines, 2) if lines else None,
            "flagged": bronze.get("frames_with_quality_issues") or 0,
            "repeated": bronze.get("duplicate_frames") or 0,
            "contract_violations": bronze.get("frames_with_violations") or 0,
            "seq_gaps": bronze.get("seq_gaps") or 0,
            "issues": dict(sorted(issues.items(), key=lambda kv: -kv[1])[:6]),
        },
        "silver": {
            "rows": silver.get("silver_rows"),
            "duplicates_removed": silver.get("duplicates_removed"),
            "valid_rows": silver.get("valid_rows"),
            "servo_rows": silver.get("servo_reading_rows"),
            "walks": silver.get("walk_sessions"),
            "walks_with_falls": silver.get("walks_with_falls"),
            "avg_walk_s": silver.get("avg_walk_duration_s"),
            "longest_walk_s": silver.get("max_walk_duration_s"),
            "alerts": {
                "FALL_DETECTED": silver.get("fall_frames"),
                "SERVO_OVERHEAT": silver.get("overheat_frames"),
                "LOW_VOLTAGE": silver.get("low_voltage_frames"),
            },
        },
        "telemetry": tel,
        "engineering": dict(ship, tests=tests),
    }


def history_entry(status):
    r, q = status["run"], status["quality"]
    return {
        "t": status["updated"],
        "ok": r["ok"],
        "frames": r["frames"],
        "fps": r["frames_per_s"],
        "pass": q["pass_rate"],
        "flagged": q["flagged"],
        "url": r["url"],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write the Duckomo live status files")
    ap.add_argument("--report", default="uat-report/report.json")
    ap.add_argument("--bronze", default="uat/bronze.jsonl")
    ap.add_argument("--elapsed", type=float, default=None, help="seconds the pipeline run took")
    ap.add_argument("--tests", type=int, default=None, help="number of collected tests")
    ap.add_argument("--history-in", default=None, help="history.json from the previous run")
    ap.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY", "SykamVenkata/duckomo-realtime-lakehouse"))
    ap.add_argument("--run-url", default=None)
    ap.add_argument("--no-api", action="store_true", help="skip GitHub API calls (tests, offline)")
    ap.add_argument("--out-dir", default="live")
    args = ap.parse_args(argv)

    now = dt.datetime.now(dt.UTC)
    run_url = args.run_url
    if not run_url and os.getenv("GITHUB_RUN_ID"):
        run_url = f"{os.getenv('GITHUB_SERVER_URL', 'https://github.com')}/{args.repo}/actions/runs/{os.getenv('GITHUB_RUN_ID')}"
    report = load_json(args.report)
    ship = {} if args.no_api else shipping(args.repo, os.getenv("GITHUB_TOKEN"), now)
    status = build(report, telemetry(args.bronze), args.elapsed, args.tests, ship, now, run_url)

    history = load_json(args.history_in, []) or []
    if not isinstance(history, list):
        history = []
    history = (history + [history_entry(status)])[-HISTORY_KEEP:]
    status["history_summary"] = {
        "runs": len(history),
        "healthy": sum(1 for h in history if h.get("ok")),
    }

    os.makedirs(args.out_dir, exist_ok=True)
    for name, data in (("status.json", status), ("history.json", history)):
        with open(os.path.join(args.out_dir, name), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.write("\n")
    print(json.dumps(status["run"] | {"pass_rate": status["quality"]["pass_rate"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
