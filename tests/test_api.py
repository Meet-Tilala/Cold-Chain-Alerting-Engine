"""REST API (Appendix E, 'API'): auth scopes, validation, idempotency, replay."""
import random
import sqlite3

import pytest
from conftest import SEED
from fastapi.testclient import TestClient

from coldchain.api import Settings, create_app
from coldchain.ingest import load_records

INGEST = {"X-API-Key": "ingest-key"}
READ = {"X-API-Key": "read-key"}


@pytest.fixture
def client(tmp_path):
    s = Settings(ingest_keys=("ingest-key",), read_keys=("read-key",), db_path=str(tmp_path / "t.db"),
                 profile_path=None, watch_silence=False, log_level="WARNING")
    with TestClient(create_app(s)) as c:
        yield c


def seed_rows():
    return load_records(SEED)


# ---------------------------------------------------------------- auth

def test_health_needs_no_key(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert client.get("/ready").json()["status"] == "ready"


def test_401_without_key(client):
    assert client.get("/alerts").status_code == 401
    assert client.post("/readings", json={"readings": seed_rows()}).status_code == 401


def test_401_with_unknown_key(client):
    assert client.get("/alerts", headers={"X-API-Key": "nope"}).status_code == 401


def test_403_with_wrong_scope(client):
    assert client.post("/readings", json={"readings": seed_rows()}, headers=READ).status_code == 403
    assert client.get("/alerts", headers=INGEST).status_code == 403


def test_503_when_keys_not_configured(tmp_path):
    s = Settings(ingest_keys=(), read_keys=(), db_path=str(tmp_path / "t.db"), watch_silence=False)
    with TestClient(create_app(s)) as c:
        assert c.get("/alerts", headers=READ).status_code == 503


# ---------------------------------------------------------------- validation

def test_422_on_bad_body(client):
    assert client.post("/readings", json={"rows": []}, headers=INGEST).status_code == 422
    assert client.post("/readings", json={"readings": []}, headers=INGEST).status_code == 422
    too_many = [{"truck_id": "T-1", "timestamp": "2026-07-20T08:00:00", "temperature_c": 5}] * 1001
    assert client.post("/readings", json={"readings": too_many}, headers=INGEST).status_code == 422


def test_422_when_every_row_is_invalid(client):
    r = client.post("/readings", json={"readings": [{"truck_id": "T-1", "timestamp": "x", "temperature_c": 5}]},
                    headers=INGEST)
    assert r.status_code == 422 and "ISO-8601" in r.json()["rejected"][0]["reason"]


def test_partial_batch_reports_rejected_rows(client):
    rows = [{"truck_id": "T-1", "timestamp": "2026-07-20T08:00:00", "temperature_c": 5},
            {"truck_id": "T-1", "timestamp": "2026-07-20T08:05:00", "temperature_c": 99}]
    r = client.post("/readings", json={"readings": rows}, headers=INGEST)
    assert r.status_code == 200
    assert r.json()["accepted"] == 1 and r.json()["rejected"][0]["index"] == 1


def test_bad_query_params(client):
    assert client.get("/alerts?status=WHATEVER", headers=READ).status_code == 422
    assert client.get("/alerts?truck_id=bad%20id;", headers=READ).status_code == 422


# ---------------------------------------------------------------- behaviour

def test_seed_end_to_end(client):
    r = client.post("/readings", json={"readings": seed_rows()}, headers=INGEST)
    assert r.status_code == 200 and r.json()["accepted"] == 54
    alerts = client.get("/alerts?status=OPEN", headers=READ).json()["alerts"]
    assert sorted(a["truck_id"] for a in alerts) == ["T-01", "T-04", "T-05"]
    t4 = client.get("/trucks/T-04", headers=READ).json()
    assert t4["state"] == "RECOVERING" and t4["open_alerts"][0]["duration_min"] == 20
    assert t4["open_alerts"][0]["summary"].startswith("Truck T-04")
    assert client.get("/trucks/NOPE", headers=READ).status_code == 404


def test_re_post_is_idempotent(client):
    client.post("/readings", json={"readings": seed_rows()}, headers=INGEST)
    r = client.post("/readings", json={"readings": seed_rows()}, headers=INGEST)
    assert r.json()["accepted"] == 0 and r.json()["duplicates"] == 54 and r.json()["alert_events"] == []
    assert client.get("/alerts", headers=READ).json()["count"] == 3


def test_one_reading_at_a_time_in_random_order_gives_same_alerts(client):
    rows = seed_rows()
    random.Random(42).shuffle(rows)
    for row in rows:
        assert client.post("/readings", json={"readings": [row]}, headers=INGEST).status_code == 200
    alerts = client.get("/alerts", headers=READ).json()["alerts"]
    assert sorted((a["truck_id"], a["started_at"], a["fired_at"]) for a in alerts) == [
        ("T-01", "2026-07-20T08:10:00+00:00", "2026-07-20T08:25:00+00:00"),
        ("T-04", "2026-07-20T08:25:00+00:00", "2026-07-20T08:40:00+00:00"),
        ("T-05", "2026-07-20T08:10:00+00:00", "2026-07-20T08:25:00+00:00"),
    ]


def test_late_reading_that_moves_episode_start_replaces_alert(client):
    base = [{"truck_id": "L-1", "timestamp": f"2026-07-20T08:{m:02d}:00", "temperature_c": 9.0}
            for m in (10, 15, 20, 25)]
    client.post("/readings", json={"readings": base}, headers=INGEST)
    late = {"truck_id": "L-1", "timestamp": "2026-07-20T08:05:00", "temperature_c": 9.0}
    client.post("/readings", json={"readings": [late]}, headers=INGEST)
    alerts = client.get("/alerts?truck_id=L-1", headers=READ).json()["alerts"]
    assert len(alerts) == 1 and alerts[0]["started_at"] == "2026-07-20T08:05:00+00:00"


def test_conflicting_duplicate_via_api_keeps_higher(client):
    row = {"truck_id": "C-1", "timestamp": "2026-07-20T08:00:00", "temperature_c": 7.0}
    client.post("/readings", json={"readings": [row]}, headers=INGEST)
    r = client.post("/readings", json={"readings": [dict(row, temperature_c=8.4)]}, headers=INGEST)
    assert r.json()["conflicts"][0]["kept_c"] == 8.4
    assert client.get("/trucks/C-1", headers=READ).json()["latest_reading"]["temperature_c"] == 8.4


def test_state_survives_restart(tmp_path):
    s = Settings(ingest_keys=("i",), read_keys=("r",), db_path=str(tmp_path / "t.db"), watch_silence=False)
    with TestClient(create_app(s)) as c:
        c.post("/readings", json={"readings": seed_rows()}, headers={"X-API-Key": "i"})
    with TestClient(create_app(s)) as c:
        assert c.get("/alerts", headers={"X-API-Key": "r"}).json()["count"] == 3


def test_one_open_alert_index_is_enforced(tmp_path):
    from coldchain.store import Store
    st = Store(tmp_path / "x.db")
    row = ("T-1", "TEMP_EXCURSION", "WARNING", "OPEN", "a", "a", None, None, None, None, None, "", "", "{}", "")
    st._conn.execute("INSERT INTO alerts VALUES ('id1',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
    with pytest.raises(sqlite3.IntegrityError):
        st._conn.execute("INSERT INTO alerts VALUES ('id2',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)


def test_silence_watchdog_mode_flags_old_data(tmp_path):
    s = Settings(ingest_keys=("i",), read_keys=("r",), db_path=str(tmp_path / "t.db"),
                 watch_silence=True, watchdog_interval_s=3600)
    with TestClient(create_app(s)) as c:
        c.post("/readings", json={"readings": seed_rows()}, headers={"X-API-Key": "i"})
        trucks = c.get("/trucks", headers={"X-API-Key": "r"}).json()["trucks"]
        assert {t["state"] for t in trucks} == {"SENSOR_SILENT"}
        silent = c.get("/alerts?type=SENSOR_SILENT&status=OPEN", headers={"X-API-Key": "r"}).json()
        assert silent["count"] == 5
        # temperature alerts stay open while the truck is silent
        assert c.get("/alerts?type=TEMP_EXCURSION&status=OPEN", headers={"X-API-Key": "r"}).json()["count"] == 3
