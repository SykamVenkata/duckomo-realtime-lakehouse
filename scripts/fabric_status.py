"""
Read the live state of Duckomo's Microsoft Fabric workspace for https://duckomo.com.

The hourly live-status workflow calls this script with a read only service principal
(Viewer on the workspace). It asks the Eventhouse how fresh the stream is, counts quality
and alerts over the last day with the same RobotState() function the dashboard uses, and
lists the workspace items and the last Silver and Gold notebook run. It writes fabric.json,
which the site reads.

Only counts, states and times go into the file: no URIs, IDs, names of people or secrets.
When Fabric cannot be reached the previous values are kept and marked stale, so the site
never shows a blank panel, and the script always exits 0 so the rest of the hourly run goes on.

Settings come from the environment (GitHub secrets in the workflow):
    FABRIC_TENANT_ID, FABRIC_CLIENT_ID, FABRIC_CLIENT_SECRET   the service principal
    FABRIC_KQL_URI, FABRIC_KQL_DB                               the Eventhouse query endpoint
    FABRIC_WORKSPACE_ID                                         the workspace to describe
    FABRIC_NOTEBOOK_NAME                                        optional, default nb_duckomo_medallion

    python scripts/fabric_status.py --prev prev-fabric.json --out live/fabric.json
"""

import argparse
import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request

FABRIC_API = "https://api.fabric.microsoft.com/v1"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
KUSTO_SCOPES = ("https://kusto.kusto.windows.net/.default", "https://api.kusto.windows.net/.default")
LIVE_MINUTES = 5
RECENT_MINUTES = 60

# Freshness of the raw stream. ingestion_time() is when the Eventhouse received the row.
Q_STREAM = """robot_telemetry_raw
| extend t = ingestion_time()
| summarize last_event = max(t), events_1h = countif(t > ago(1h)),
            events_24h = countif(t > ago(24h)), total = count()"""

# Quality and alert minutes over the last day, with the thresholds of fabric/kql/20_alerts.kql.
Q_QUALITY = """RobotState(1d)
| extend tilt = max_of(abs(roll_deg), abs(pitch_deg)), m = bin(captured_at, 1m)
| summarize frames = count(), valid = countif(is_valid),
            fall = dcountif(m, is_valid and fallen),
            tilt = dcountif(m, is_valid and not(fallen) and tilt > 45.0),
            overheat = dcountif(m, is_valid and max_servo_temp_c > 65.0),
            low_voltage = dcountif(m, is_valid and supply_voltage_v < 7.0)"""

ITEM_KINDS = {
    "Eventstream": "eventstreams",
    "Eventhouse": "eventhouses",
    "KQLDatabase": "kql_databases",
    "KQLDashboard": "dashboards",
    "Reflex": "activators",
    "Lakehouse": "lakehouses",
    "Notebook": "notebooks",
    "DataPipeline": "pipelines",
}


class FabricError(Exception):
    """A short, safe reason (no response bodies) for the site and the run log."""


def now_utc():
    return dt.datetime.now(dt.UTC)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def parse_time(value):
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def http(method, url, headers=None, data=None, timeout=30):
    """One HTTP call that returns parsed JSON. Replaced in tests."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https endpoints)
        return json.loads(r.read().decode("utf-8") or "{}")


def call(step, method, url, **kw):
    try:
        return http(method, url, **kw)
    except urllib.error.HTTPError as e:
        raise FabricError(f"{step}_http_{e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise FabricError(f"{step}_unreachable") from None


def token(cfg, scope):
    body = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "scope": scope,
        }
    ).encode()
    url = f"https://login.microsoftonline.com/{cfg['tenant_id']}/oauth2/v2.0/token"
    res = call("auth", "POST", url, headers={"Content-Type": "application/x-www-form-urlencoded"}, data=body)
    if not res.get("access_token"):
        raise FabricError("auth_no_token")
    return res["access_token"]


def kql(cfg, tok, csl):
    """Run one query and return the first row of the primary result as a dict."""
    url = cfg["kql_uri"].rstrip("/") + "/v1/rest/query"
    body = json.dumps({"db": cfg["kql_db"], "csl": csl}).encode()
    headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    res = call("kql", "POST", url, headers=headers, data=body)
    tables = res.get("Tables") or []
    if not tables or not tables[0].get("Rows"):
        return {}
    cols = [c["ColumnName"] for c in tables[0]["Columns"]]
    return dict(zip(cols, tables[0]["Rows"][0], strict=False))


def kusto_token(cfg):
    """Fabric Eventhouses accept the Kusto audience; try the two common ones."""
    last = None
    for scope in KUSTO_SCOPES + (cfg["kql_uri"].rstrip("/") + "/.default",):
        try:
            tok = token(cfg, scope)
            kql(cfg, tok, "print ok = 1")
            return tok
        except FabricError as e:
            last = e
    raise last or FabricError("kql_auth")


def stream_state(minutes):
    if minutes is None:
        return "no_data"
    if minutes <= LIVE_MINUTES:
        return "live"
    if minutes <= RECENT_MINUTES:
        return "recent"
    return "idle"


def eventhouse(cfg, at):
    tok = kusto_token(cfg)
    s = kql(cfg, tok, Q_STREAM)
    last = parse_time(s.get("last_event"))
    minutes = None if last is None else max(0, round((at - last).total_seconds() / 60))
    stream = {
        "state": stream_state(minutes),
        "last_event": iso(last),
        "minutes_since": minutes,
        "events_1h": int(s.get("events_1h") or 0),
        "events_24h": int(s.get("events_24h") or 0),
        "total": int(s.get("total") or 0),
    }
    quality = alerts = None
    try:
        q = kql(cfg, tok, Q_QUALITY)
        frames, valid = int(q.get("frames") or 0), int(q.get("valid") or 0)
        quality = {
            "frames_24h": frames,
            "valid_24h": valid,
            "pass_rate": round(100 * valid / frames, 2) if frames else None,
        }
        alerts = {k: int(q.get(k) or 0) for k in ("fall", "tilt", "overheat", "low_voltage")}
    except FabricError:
        # RobotState() missing or changed: freshness still counts, the rest stays empty.
        pass
    return stream, quality, alerts


def workspace(cfg, at):
    tok = token(cfg, FABRIC_SCOPE)
    headers = {"Authorization": f"Bearer {tok}"}
    ws = cfg["workspace_id"]
    items = call("items", "GET", f"{FABRIC_API}/workspaces/{ws}/items", headers=headers).get("value", [])
    counts = {v: 0 for v in ITEM_KINDS.values()}
    notebook = None
    for it in items:
        kind = ITEM_KINDS.get(it.get("type"))
        if kind:
            counts[kind] += 1
        if it.get("type") == "Notebook" and it.get("displayName") == cfg["notebook_name"]:
            notebook = it.get("id")

    lakehouse = {"state": "not_scheduled", "last_run": None, "status": None}
    if notebook:
        url = f"{FABRIC_API}/workspaces/{ws}/items/{notebook}/jobs/instances"
        try:
            runs = call("jobs", "GET", url, headers=headers).get("value", [])
        except FabricError:
            runs = []
        runs = sorted(runs, key=lambda r: r.get("startTimeUtc") or "", reverse=True)
        if runs:
            r = runs[0]
            status = r.get("status")
            ended = parse_time(r.get("endTimeUtc") or r.get("startTimeUtc"))
            lakehouse = {
                "state": {"Completed": "passed", "Failed": "failed", "Cancelled": "failed"}.get(status, "running"),
                "last_run": iso(ended),
                "status": status,
            }
        else:
            lakehouse["state"] = "never_run"

    capacity = "unknown"
    try:
        info = call("workspace", "GET", f"{FABRIC_API}/workspaces/{ws}", headers=headers)
        cap_id = info.get("capacityId")
        caps = call("capacities", "GET", f"{FABRIC_API}/capacities", headers=headers).get("value", [])
        for c in caps:
            if c.get("id") == cap_id:
                capacity = {"Active": "running", "Inactive": "paused"}.get(c.get("state"), "unknown")
    except FabricError:
        pass
    return counts, lakehouse, capacity


def config():
    cfg = {
        "tenant_id": os.getenv("FABRIC_TENANT_ID", "").strip(),
        "client_id": os.getenv("FABRIC_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("FABRIC_CLIENT_SECRET", "").strip(),
        "kql_uri": os.getenv("FABRIC_KQL_URI", "").strip(),
        "kql_db": os.getenv("FABRIC_KQL_DB", "").strip(),
        "workspace_id": os.getenv("FABRIC_WORKSPACE_ID", "").strip(),
        "notebook_name": os.getenv("FABRIC_NOTEBOOK_NAME", "nb_duckomo_medallion").strip(),
    }
    needed = ("tenant_id", "client_id", "client_secret", "kql_uri", "kql_db")
    return cfg if all(cfg[k] for k in needed) else None


def build(cfg, prev=None, at=None):
    at = at or now_utc()
    out = {"updated": iso(at), "configured": cfg is not None, "ok": False, "errors": []}
    if cfg is None:
        out["errors"].append("not_configured")
        return out
    try:
        out["stream"], out["quality_24h"], out["alerts_24h"] = eventhouse(cfg, at)
    except FabricError as e:
        out["errors"].append(str(e))
    if cfg.get("workspace_id"):
        try:
            out["items"], out["lakehouse"], out["capacity"] = workspace(cfg, at)
        except FabricError as e:
            out["errors"].append(str(e))
    out["ok"] = "stream" in out
    # Keep the last good values, marked stale, when this hour could not reach Fabric.
    if prev and isinstance(prev, dict):
        for key in ("stream", "quality_24h", "alerts_24h", "items", "lakehouse", "capacity"):
            if key not in out and prev.get(key) is not None:
                out[key] = prev[key]
                out["stale_since"] = prev.get("stale_since") or prev.get("updated")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write fabric.json for the Duckomo site")
    ap.add_argument("--prev", default=None, help="fabric.json from the previous run")
    ap.add_argument("--out", default="live/fabric.json")
    args = ap.parse_args(argv)
    prev = None
    if args.prev and os.path.exists(args.prev):
        try:
            with open(args.prev, encoding="utf-8") as f:
                prev = json.load(f)
        except (OSError, ValueError):
            prev = None
    out = build(config(), prev)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    summary = {"ok": out["ok"], "errors": out["errors"], "stream": (out.get("stream") or {}).get("state")}
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
