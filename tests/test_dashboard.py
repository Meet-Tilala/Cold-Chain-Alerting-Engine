"""Dashboard page, chart data endpoint and demo-mode data loader."""
import sqlite3

import pytest
from conftest import SEED
from fastapi.testclient import TestClient

from coldchain.api import Settings, create_app
from coldchain.ingest import load_records
from coldchain.store import Store

INGEST = {"X-API-Key": "ingest-key"}
READ = {"X-API-Key": "read-key"}


def make(tmp_path, demo):
    s = Settings(ingest_keys=("ingest-key",), read_keys=("read-key",), db_path=str(tmp_path / "t.db"),
                 watch_silence=False, log_level="WARNING", demo_mode=demo)
    return TestClient(create_app(s))


@pytest.fixture
def demo(tmp_path):
    with make(tmp_path, True) as c:
        yield c


@pytest.fixture
def live(tmp_path):
    with make(tmp_path, False) as c:
        yield c


def test_dashboard_page_is_served_without_data(live):
    r = live.get("/dashboard")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Cold-Chain Alerting" in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "T-01" not in r.text   # the page holds no sensor data; it calls the API with a key


def test_root_redirects_to_dashboard(live):
    r = live.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/dashboard"


def test_meta_reports_mode(live, demo):
    assert live.get("/meta").json()["demo_mode"] is False
    assert demo.get("/meta").json()["datasets"] == ["seed", "edge_cases"]


def test_demo_endpoints_are_hidden_when_demo_mode_is_off(live):
    assert live.post("/demo/load", json={"dataset": "seed"}, headers=INGEST).status_code == 404
    assert live.post("/demo/reset", headers=INGEST).status_code == 404


def test_demo_load_needs_the_ingest_key(demo):
    assert demo.post("/demo/load", json={"dataset": "seed"}).status_code == 401
    assert demo.post("/demo/load", json={"dataset": "seed"}, headers=READ).status_code == 403
    assert demo.post("/demo/load", json={"dataset": "nope"}, headers=INGEST).status_code == 422


def test_demo_load_shuffled_gives_the_expected_alerts_and_reset_clears(demo):
    r = demo.post("/demo/load", json={"dataset": "seed", "shuffle": True}, headers=INGEST).json()
    assert r["accepted"] == 54 and r["alert_events"] == 3
    open_ = demo.get("/alerts?status=OPEN", headers=READ).json()["alerts"]
    assert sorted(a["truck_id"] for a in open_) == ["T-01", "T-04", "T-05"]
    r = demo.post("/demo/load", json={"dataset": "edge_cases"}, headers=INGEST).json()
    assert r["rejected"] == 2 and r["conflicts"] == 1 and r["duplicates"] == 1
    assert demo.post("/demo/reset", headers=INGEST).json() == {"status": "reset"}
    assert demo.get("/trucks", headers=READ).json()["trucks"] == []


def test_truck_readings_for_charts(demo):
    demo.post("/readings", json={"readings": load_records(SEED)}, headers=INGEST)
    assert demo.get("/trucks/T-02/readings").status_code == 401
    body = demo.get("/trucks/T-02/readings", headers=READ).json()
    assert len(body["readings"]) == 11 and body["profile"]["max_temp_c"] == 8.0
    assert body["profile"]["min_temp_c"] == 2.0
    assert len(body["suppressed"]) == 1 and body["suppressed"][0]["peak_c"] == 8.9
    assert demo.get("/trucks/NOPE/readings", headers=READ).status_code == 404
    fleet = {t["truck_id"]: t for t in demo.get("/trucks", headers=READ).json()["trucks"]}
    assert fleet["T-01"]["latest_temperature_c"] == 7.0 and fleet["T-01"]["reading_count"] == 11


def test_v2_0_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE truck_state (truck_id TEXT PRIMARY KEY, profile TEXT NOT NULL, state TEXT NOT NULL,
        episode_start TEXT, last_violation_ts TEXT, recovery_start TEXT, last_seen_ts TEXT, peak_c REAL,
        open_alert_id TEXT, verdict TEXT, updated_at TEXT NOT NULL)""")
    conn.commit()
    conn.close()
    st = Store(path)
    cols = {r[1] for r in st._conn.execute("PRAGMA table_info(truck_state)")}
    assert "suppressed_json" in cols
