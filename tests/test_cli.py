"""Golden output of the CLI on the seed data (R7)."""
import json

from conftest import PROFILES, ROOT, SEED

from coldchain.cli import main

GOLDEN = ROOT / "tests" / "golden" / "seed_report.txt"


def test_table_report_matches_golden(capsys, monkeypatch):
    monkeypatch.chdir(ROOT)
    assert main(["run", "data/sensor_readings.json"]) == 0
    assert capsys.readouterr().out == GOLDEN.read_text(encoding="utf-8")


def test_json_report(capsys):
    assert main(["run", str(SEED), "--profile", str(PROFILES), "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["alert_count"] == 3
    assert {t["truck_id"]: len(t["alerts"]) for t in out["trucks"]} == {
        "T-01": 1, "T-02": 0, "T-03": 0, "T-04": 1, "T-05": 1}


def test_as_of_now_flags_every_truck_silent(capsys):
    assert main(["run", str(SEED), "--as-of", "now", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert all(t["state"] == "SENSOR_SILENT" for t in out["trucks"])


def test_missing_file_is_a_clean_error(capsys):
    assert main(["run", "nope.json"]) == 2
    assert "error" in capsys.readouterr().err
