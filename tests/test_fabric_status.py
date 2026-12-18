"""fabric.json for duckomo.com: freshness states, safe errors, stale fallback, no secrets in output."""

import datetime as dt
import json
import os
import sys
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import fabric_status as fs  # noqa: E402

AT = dt.datetime(2026, 12, 18, 7, 0, tzinfo=dt.UTC)
CFG = {
    "tenant_id": "tenant-123",
    "client_id": "client-456",
    "client_secret": "s3cret-value",
    "kql_uri": "https://example.kusto.fabric.microsoft.com",
    "kql_db": "eh_duckomo",
    "workspace_id": "ws-789",
    "notebook_name": "nb_duckomo_medallion",
}


def table(row):
    return {"Tables": [{"Columns": [{"ColumnName": k} for k in row], "Rows": [list(row.values())]}]}


def fake_fabric(last_event="2026-12-18T04:00:00Z", notebook=True, fail=None):
    def http(method, url, headers=None, data=None, timeout=30):
        if fail and fail in url:
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        if "oauth2" in url:
            return {"access_token": "tok"}
        if url.endswith("/v1/rest/query"):
            csl = json.loads(data)["csl"]
            if csl.startswith("print"):
                return table({"ok": 1})
            if "robot_telemetry_raw" in csl:
                return table({"last_event": last_event, "events_1h": 0, "events_24h": 1200, "total": 67342})
            return table({"frames": 1000, "valid": 970, "fall": 2, "tilt": 3, "overheat": 0, "low_voltage": 1})
        if url.endswith("/items"):
            items = [
                {"type": "Eventstream", "displayName": "es_duckomo_telemetry", "id": "1"},
                {"type": "Eventhouse", "displayName": "eh_duckomo", "id": "2"},
                {"type": "KQLDashboard", "displayName": "rtd_duckomo_live", "id": "3"},
                {"type": "Reflex", "displayName": "act_duckomo_alerts", "id": "4"},
            ]
            if notebook:
                items.append({"type": "Notebook", "displayName": "nb_duckomo_medallion", "id": "nb1"})
            return {"value": items}
        if url.endswith("/jobs/instances"):
            return {
                "value": [
                    {"status": "Failed", "startTimeUtc": "2026-12-17T05:00:00Z", "endTimeUtc": "2026-12-17T05:02:00Z"},
                    {
                        "status": "Completed",
                        "startTimeUtc": "2026-12-18T06:00:00Z",
                        "endTimeUtc": "2026-12-18T06:03:00Z",
                    },
                ]
            }
        if url.endswith("/capacities"):
            return {"value": [{"id": "cap1", "state": "Active"}]}
        if "/workspaces/" in url:
            return {"capacityId": "cap1"}
        raise AssertionError(url)

    return http


def test_full_status(monkeypatch):
    monkeypatch.setattr(fs, "http", fake_fabric())
    out = fs.build(CFG, at=AT)
    assert out["ok"] is True and out["errors"] == []
    assert out["stream"] == {
        "state": "idle",
        "last_event": "2026-12-18T04:00:00Z",
        "minutes_since": 180,
        "events_1h": 0,
        "events_24h": 1200,
        "total": 67342,
    }
    assert out["quality_24h"]["pass_rate"] == 97.0
    assert out["alerts_24h"] == {"fall": 2, "tilt": 3, "overheat": 0, "low_voltage": 1}
    assert out["items"]["eventstreams"] == 1 and out["items"]["activators"] == 1
    assert out["lakehouse"] == {"state": "passed", "last_run": "2026-12-18T06:03:00Z", "status": "Completed"}
    assert out["capacity"] == "running"


def test_live_and_recent_states():
    assert fs.stream_state(2) == "live"
    assert fs.stream_state(30) == "recent"
    assert fs.stream_state(61) == "idle"
    assert fs.stream_state(None) == "no_data"


def test_no_notebook_is_not_scheduled(monkeypatch):
    monkeypatch.setattr(fs, "http", fake_fabric(notebook=False))
    assert fs.build(CFG, at=AT)["lakehouse"]["state"] == "not_scheduled"


def test_kql_forbidden_keeps_previous_values_marked_stale(monkeypatch):
    monkeypatch.setattr(fs, "http", fake_fabric(fail="/v1/rest/query"))
    prev = {"updated": "2026-12-18T06:17:00Z", "stream": {"state": "live", "total": 5}}
    out = fs.build(CFG, prev=prev, at=AT)
    assert out["ok"] is False
    assert out["errors"][0] == "kql_http_403"
    assert out["stream"] == {"state": "live", "total": 5}
    assert out["stale_since"] == "2026-12-18T06:17:00Z"


def test_not_configured(monkeypatch, tmp_path):
    for k in ("FABRIC_TENANT_ID", "FABRIC_CLIENT_ID", "FABRIC_CLIENT_SECRET", "FABRIC_KQL_URI", "FABRIC_KQL_DB"):
        monkeypatch.delenv(k, raising=False)
    out_path = tmp_path / "fabric.json"
    assert fs.main(["--out", str(out_path)]) == 0
    out = json.loads(out_path.read_text(encoding="utf-8"))
    assert out["configured"] is False and out["errors"] == ["not_configured"]


def test_output_has_no_secrets_or_ids(monkeypatch, tmp_path):
    for k, v in {
        "FABRIC_TENANT_ID": CFG["tenant_id"],
        "FABRIC_CLIENT_ID": CFG["client_id"],
        "FABRIC_CLIENT_SECRET": CFG["client_secret"],
        "FABRIC_KQL_URI": CFG["kql_uri"],
        "FABRIC_KQL_DB": CFG["kql_db"],
        "FABRIC_WORKSPACE_ID": CFG["workspace_id"],
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(fs, "http", fake_fabric())
    out_path = tmp_path / "fabric.json"
    fs.main(["--out", str(out_path)])
    text = out_path.read_text(encoding="utf-8")
    for value in ("tenant-123", "client-456", "s3cret-value", "kusto.fabric", "ws-789", "cap1", "nb1"):
        assert value not in text
