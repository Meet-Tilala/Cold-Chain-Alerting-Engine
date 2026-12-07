"""Data quality (Appendix E): validation, duplicates, ordering, time zones."""
from datetime import datetime, timedelta, timezone

import pytest

from coldchain.config import load_config
from coldchain.engine import evaluate_all
from coldchain.ingest import ingest, parse_timestamp, validate_record

GOOD = {"truck_id": "T-09", "timestamp": "2026-07-20T08:00:00", "temperature_c": 5.0, "humidity_pct": 50}


def rec(**over):
    r = dict(GOOD)
    r.update(over)
    return r


def test_exact_duplicate_is_dropped():
    res = ingest([GOOD, dict(GOOD)])
    assert res.accepted == 1 and res.duplicates == 1 and res.conflicts == []


def test_conflicting_duplicate_keeps_higher_temperature():
    res = ingest([rec(temperature_c=7.0), rec(temperature_c=9.0), rec(temperature_c=8.0)])
    assert res.accepted == 1
    assert res.by_truck["T-09"][0].temperature_c == 9.0
    assert len(res.conflicts) == 2 and res.conflicts[0]["kept_c"] == 9.0


@pytest.mark.parametrize("bad, reason", [
    (rec(temperature_c=61), "outside"),
    (rec(temperature_c=-41), "outside"),
    (rec(temperature_c="9.0"), "must be a number"),
    (rec(temperature_c=True), "must be a number"),
    (rec(temperature_c=float("nan")), "finite"),
    (rec(humidity_pct=101), "humidity_pct"),
    (rec(timestamp="yesterday"), "ISO-8601"),
    (rec(timestamp=None), "ISO-8601"),
    (rec(truck_id="T 09; DROP TABLE"), "truck_id"),
    (rec(truck_id="x" * 33), "truck_id"),
    ({"truck_id": "T-09", "timestamp": "2026-07-20T08:00:00"}, "required"),
    ("not an object", "object"),
])
def test_invalid_rows_are_rejected_with_a_reason(bad, reason):
    res = ingest([bad, GOOD])
    assert res.accepted == 1 and len(res.rejected) == 1
    assert reason in res.rejected[0].reason


def test_future_timestamp_rejected():
    now = datetime(2026, 7, 20, 8, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="future"):
        validate_record(rec(timestamp="2026-07-20T08:06:00"), now=now)
    assert validate_record(rec(timestamp="2026-07-20T08:05:00"), now=now)


def test_naive_timestamps_are_utc_and_offsets_are_converted():
    assert parse_timestamp("2026-07-20T08:00:00") == datetime(2026, 7, 20, 8, tzinfo=timezone.utc)
    assert parse_timestamp("2026-07-20T10:00:00+02:00") == datetime(2026, 7, 20, 8, tzinfo=timezone.utc)
    assert parse_timestamp("2026-07-20T08:00:00Z") == datetime(2026, 7, 20, 8, tzinfo=timezone.utc)


def test_same_instant_in_two_zones_is_a_duplicate():
    res = ingest([rec(timestamp="2026-07-20T08:00:00Z"), rec(timestamp="2026-07-20T09:00:00+01:00")])
    assert res.accepted == 1 and res.duplicates == 1


def test_interleaved_trucks_do_not_merge():
    """Starter defect (c): episodes only split on truck change."""
    t0 = datetime(2026, 7, 20, 8, tzinfo=timezone.utc)
    rows = []
    for i in range(4):
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        rows.append({"truck_id": "A", "timestamp": ts, "temperature_c": 9.0})
        rows.append({"truck_id": "B", "timestamp": ts, "temperature_c": 9.0 if i < 2 else 6.0})
    out = {r.truck_id: r for r in evaluate_all(ingest(rows).by_truck, load_config())}
    assert len(out["A"].alerts) == 1 and out["B"].alerts == []


def test_readings_are_sorted_per_truck(seed):
    for readings in seed.by_truck.values():
        assert readings == sorted(readings, key=lambda r: r.ts)
