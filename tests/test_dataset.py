"""One test per seed truck (Appendix E, 'Dataset')."""
from datetime import datetime, timezone

from coldchain.engine import evaluate_all
from coldchain.models import AlertStatus, AlertType, Severity, TruckState


def at(hh, mm):
    return datetime(2026, 7, 20, hh, mm, tzinfo=timezone.utc)


def results(seed, config):
    return {r.truck_id: r for r in evaluate_all(seed.by_truck, config)}


def test_seed_loads_cleanly(seed):
    assert seed.accepted == 54
    assert not seed.rejected and seed.duplicates == 0 and not seed.conflicts


def test_t01_one_warning_alert_fires_at_0825_still_open(seed, config):
    t = results(seed, config)["T-01"]
    assert len(t.alerts) == 1
    a = t.alerts[0]
    assert (a.type, a.severity, a.status) == (AlertType.TEMP_EXCURSION, Severity.WARNING, AlertStatus.OPEN)
    assert a.started_at == at(8, 10) and a.fired_at == at(8, 25) and a.last_violation_at == at(8, 40)
    assert a.duration_min == 30 and a.peak_c == 9.6 and a.reading_count == 7
    assert t.state == TruckState.RECOVERING  # 08:45 7.5 and 08:50 7.0 is only 5 of 10 min


def test_t02_single_blip_never_alerts(seed, config):
    t = results(seed, config)["T-02"]
    assert t.alerts == []
    assert len(t.suppressed) == 1 and t.suppressed[0].peak_c == 8.9


def test_t03_clean_control(seed, config):
    t = results(seed, config)["T-03"]
    assert t.alerts == [] and t.suppressed == [] and t.state == TruckState.OK


def test_t04_missing_reading_is_bridged_and_duration_is_20_min(seed, config):
    t = results(seed, config)["T-04"]
    assert len(t.alerts) == 1
    a = t.alerts[0]
    assert a.started_at == at(8, 25) and a.fired_at == at(8, 40)
    assert a.duration_min == 20          # by timestamps; the starter's count-based logic says 15
    assert a.reading_count == 4 and a.peak_c == 9.1
    assert a.bridged_gaps == [at(8, 35)]
    assert "1 missing reading bridged at 08:35" in a.reason
    # episode 1 (08:05 to 08:10, 5 min) is a blip
    assert len(t.suppressed) == 1 and t.suppressed[0].duration_min == 5


def test_t05_shuffled_gives_the_same_answer_as_t01(seed, config):
    r = results(seed, config)
    t1, t5 = r["T-01"].alerts, r["T-05"].alerts
    assert len(t5) == 1

    def strip(a):
        d = a.to_dict()
        d.pop("alert_id")
        d.pop("truck_id")
        d.pop("reason")
        for e in d["evidence"]:
            e.pop("truck_id")
        return d

    assert strip(t1[0]) == strip(t5[0])
    assert r["T-05"].state == r["T-01"].state


def test_seed_alert_totals(seed, config):
    alerts = [a for t in evaluate_all(seed.by_truck, config) for a in t.alerts]
    assert sorted(a.truck_id for a in alerts) == ["T-01", "T-04", "T-05"]
    assert all(a.type == AlertType.TEMP_EXCURSION for a in alerts)
