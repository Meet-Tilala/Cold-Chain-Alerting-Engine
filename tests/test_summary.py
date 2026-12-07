"""Template summary (R10): always available, short, and never decides an alert."""
from conftest import series

from coldchain.config import Profile
from coldchain.engine import evaluate_truck
from coldchain.summary import MAX_LEN, add_summaries


def summarised(points, as_of=None):
    r = evaluate_truck("T-9", series(points, truck="T-9"), Profile(), as_of)
    add_summaries(r.alerts, Profile())
    return r.alerts


def test_open_warm_alert_summary():
    (a,) = summarised([(0, 9), (5, 9), (10, 9.5), (15, 9)])
    assert a.summary.startswith("Truck T-9 has been above the safe limit of 8.0 °C for 15 min")
    assert "peaking at 9.5 °C" in a.summary and len(a.summary) <= MAX_LEN


def test_critical_open_alert_is_marked_urgent():
    (a,) = summarised([(0, 10.5), (5, 10.8)])
    assert a.summary.startswith("URGENT: ")


def test_cold_and_resolved_summary():
    (a,) = summarised([(0, 1), (5, 1), (10, 1), (15, 1), (20, 3), (25, 3), (30, 3)])
    assert "below the safe limit of 2.0 °C" in a.summary and "recovered at" in a.summary


def test_silence_summary():
    from datetime import timedelta

    from conftest import T0
    (a,) = summarised([(0, 5)], as_of=T0 + timedelta(minutes=30))
    assert "no temperature data since 08:00" in a.summary


def test_summary_does_not_change_alert_decisions():
    pts = [(0, 9), (5, 9), (10, 9), (15, 9)]
    plain = evaluate_truck("T-9", series(pts, truck="T-9"), Profile()).alerts
    assert [a.alert_id for a in plain] == [a.alert_id for a in summarised(pts)]
