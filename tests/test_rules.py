"""Rule edges (Appendix E, 'Rule edges'), cold alerts and silence."""
from dataclasses import replace
from datetime import timedelta

from conftest import T0, series

from coldchain.config import Profile
from coldchain.engine import evaluate_truck
from coldchain.models import AlertStatus, AlertType, Severity, TruckState


def run(points, profile=None, as_of=None):
    return evaluate_truck("X-1", series(points), profile or Profile(), as_of)


def temp_alerts(result, kind=AlertType.TEMP_EXCURSION):
    return [a for a in result.alerts if a.type == kind]


# ---------------------------------------------------------------- thresholds

def test_exactly_8_0_is_not_hot():
    r = run([(0, 8.0), (5, 8.0), (10, 8.0), (15, 8.0), (20, 8.0)])
    assert r.alerts == [] and r.suppressed == []


def test_exactly_15_min_alerts():
    r = run([(0, 8.5), (5, 8.5), (10, 8.5), (15, 8.5)])
    assert len(temp_alerts(r)) == 1
    assert temp_alerts(r)[0].fired_at == T0 + timedelta(minutes=15)


def test_14_min_59_s_does_not_alert():
    r = run([(0, 8.5), (5, 8.5), (10, 8.5), (14 + 59 / 60, 8.5)])
    assert r.alerts == [] and r.state == TruckState.PENDING


def test_reading_count_never_used_for_duration():
    # 2 readings, 15 min apart (one missing at 5 and 10 would be a gap > 10, so use 10-min cadence)
    p = replace(Profile(), expected_interval_min=10)
    r = run([(0, 9.0), (10, 9.0), (15, 9.0)], p)
    assert temp_alerts(r)[0].duration_min == 15


# ---------------------------------------------------------------- gaps

def test_gap_of_10_min_is_bridged():
    r = run([(0, 9.0), (10, 9.0), (15, 9.0)])
    a = temp_alerts(r)[0]
    assert a.duration_min == 15 and len(a.bridged_gaps) == 1


def test_gap_of_11_min_ends_the_episode():
    r = run([(0, 9.0), (5, 9.0), (16, 9.0), (21, 9.0)])
    assert temp_alerts(r) == []
    assert len(r.suppressed) == 1 and "with no data" in r.suppressed[0].reason
    assert r.state == TruckState.PENDING  # new episode from 16, only 5 min so far
    assert [a.type for a in r.alerts] == [AlertType.SENSOR_SILENT]  # 11 min > 10 min silence


# ---------------------------------------------------------------- hysteresis and re-alerting

def test_flapping_around_8_gives_one_alert():
    pts = [(0, 8.5), (5, 8.5), (10, 8.5), (15, 8.5)]
    pts += [(20 + 5 * i, 7.9 if i % 2 == 0 else 8.1) for i in range(12)]
    r = run(pts)
    assert len(temp_alerts(r)) == 1 and temp_alerts(r)[0].status == AlertStatus.OPEN


def test_flapping_through_clear_level_still_one_alert():
    pts = [(0, 8.5), (5, 8.5), (10, 8.5), (15, 8.5)]
    pts += [(20 + 5 * i, 7.4 if i % 2 == 0 else 8.1) for i in range(12)]
    r = run(pts)
    assert len(temp_alerts(r)) == 1
    assert any(e["event"] == "RECOVERY_RESET" for e in temp_alerts(r)[0].events)


def test_resolves_after_10_min_at_or_below_7_5():
    r = run([(0, 9), (5, 9), (10, 9), (15, 9), (20, 7.5), (25, 7.0), (30, 7.0)])
    a = temp_alerts(r)[0]
    assert a.status == AlertStatus.RESOLVED and a.resolved_at == T0 + timedelta(minutes=30)
    assert r.state == TruckState.OK


def test_reading_between_7_5_and_8_resets_recovery():
    r = run([(0, 9), (5, 9), (10, 9), (15, 9), (20, 7.0), (25, 7.8), (30, 7.0), (35, 7.0)])
    assert temp_alerts(r)[0].status == AlertStatus.OPEN and r.state == TruckState.RECOVERING


def test_new_episode_after_resolution_is_a_new_alert():
    hot = [(0, 9), (5, 9), (10, 9), (15, 9)]
    cool = [(20, 7), (25, 7), (30, 7)]
    hot2 = [(35, 9), (40, 9), (45, 9), (50, 9)]
    r = run(hot + cool + hot2)
    assert len(temp_alerts(r)) == 2
    assert len({a.alert_id for a in temp_alerts(r)}) == 2


def test_gap_during_recovery_restarts_clear_timer():
    r = run([(0, 9), (5, 9), (10, 9), (15, 9), (20, 7.0), (35, 7.0), (40, 7.0)])
    a = temp_alerts(r)[0]
    assert a.status == AlertStatus.OPEN  # 35 -> 40 is only 5 min of proven recovery
    assert any(e["event"] == "RECOVERY_RESET" for e in a.events)


# ---------------------------------------------------------------- severity

def test_two_readings_above_10_alert_critical_at_once():
    r = run([(0, 10.5), (5, 10.6)])
    a = temp_alerts(r)[0]
    assert a.severity == Severity.CRITICAL and a.fired_at == T0 + timedelta(minutes=5)
    assert "critical fast path" in a.events[0]["detail"]


def test_one_spike_above_10_does_not_fast_path():
    r = run([(0, 10.5), (5, 9.0)])
    assert temp_alerts(r) == []


def test_spike_above_10_inside_an_open_alert_escalates_same_alert():
    r = run([(0, 9), (5, 9), (10, 9), (15, 9), (20, 10.4)])
    alerts = temp_alerts(r)
    assert len(alerts) == 1 and alerts[0].severity == Severity.CRITICAL
    assert [e["event"] for e in alerts[0].events] == ["OPENED", "ESCALATED"]


def test_episode_over_60_min_escalates_same_alert():
    r = run([(m, 9.0) for m in range(0, 70, 5)])
    alerts = temp_alerts(r)
    assert len(alerts) == 1 and alerts[0].severity == Severity.CRITICAL
    assert alerts[0].events[-1]["event"] == "ESCALATED"


# ---------------------------------------------------------------- too cold

def test_too_cold_for_15_min_alerts():
    r = run([(0, 1.5), (5, 1.2), (10, 1.0), (15, 1.4)])
    a = temp_alerts(r, AlertType.TEMP_LOW)
    assert len(a) == 1 and a[0].severity == Severity.WARNING and a[0].peak_c == 1.0
    assert "below 2.0 °C" in a[0].reason


def test_exactly_2_0_is_not_cold():
    r = run([(m, 2.0) for m in range(0, 30, 5)])
    assert r.alerts == []


def test_freezing_fast_path_is_critical():
    r = run([(0, -0.5), (5, -0.8)])
    a = temp_alerts(r, AlertType.TEMP_LOW)
    assert len(a) == 1 and a[0].severity == Severity.CRITICAL


def test_cold_clears_at_2_5_for_10_min():
    r = run([(0, 1), (5, 1), (10, 1), (15, 1), (20, 2.5), (25, 3), (30, 3)])
    a = temp_alerts(r, AlertType.TEMP_LOW)[0]
    assert a.status == AlertStatus.RESOLVED


def test_cold_rule_can_be_switched_off():
    p = replace(Profile(), min_temp_c=None)
    r = run([(0, 1), (5, 1), (10, 1), (15, 1)], p)
    assert r.alerts == []


# ---------------------------------------------------------------- silence

def test_silence_alert_opens_and_resolves_when_data_resumes():
    r = run([(0, 5), (5, 5), (30, 5)])
    s = [a for a in r.alerts if a.type == AlertType.SENSOR_SILENT]
    assert len(s) == 1 and s[0].status == AlertStatus.RESOLVED
    assert s[0].fired_at == T0 + timedelta(minutes=15) and s[0].duration_min == 25


def test_silence_never_closes_an_open_temperature_alert():
    r = run([(0, 9), (5, 9), (10, 9), (15, 9), (60, 9)])
    assert temp_alerts(r)[0].status == AlertStatus.OPEN
    assert any(a.type == AlertType.SENSOR_SILENT for a in r.alerts)


def test_silent_at_end_of_data_is_open_silence_alert():
    r = run([(0, 5), (5, 5)], as_of=T0 + timedelta(minutes=30))
    assert r.state == TruckState.SENSOR_SILENT
    s = [a for a in r.alerts if a.type == AlertType.SENSOR_SILENT]
    assert len(s) == 1 and s[0].status == AlertStatus.OPEN


def test_exactly_10_min_is_not_silent():
    r = run([(0, 5)], as_of=T0 + timedelta(minutes=10))
    assert r.alerts == [] and r.state == TruckState.OK


# ---------------------------------------------------------------- replay

def test_replay_is_idempotent_and_ids_are_stable():
    pts = [(0, 9), (5, 9), (10, 9), (15, 9)]
    first, again = run(pts).alerts, run(pts).alerts
    assert [a.to_dict() for a in first] == [a.to_dict() for a in again]
    # replaying with more data keeps the same alert id (one alert per episode)
    longer = run(pts + [(20, 9), (25, 9)]).alerts
    assert [a.alert_id for a in longer] == [a.alert_id for a in first]


def test_late_reading_replays_to_the_same_answer():
    on_time = series([(0, 9), (5, 9), (10, 9), (15, 9), (20, 9)])
    late = on_time[2:] + on_time[:2]      # first two arrive last
    a = evaluate_truck("X-1", on_time, Profile())
    b = evaluate_truck("X-1", late, Profile())
    assert [x.to_dict() for x in a.alerts] == [x.to_dict() for x in b.alerts]
