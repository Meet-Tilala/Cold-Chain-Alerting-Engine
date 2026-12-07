"""Documents why the starter alert_utils.py was replaced (design Section 2).

These tests pin the starter's wrong answers so the comparison in the design
doc is reproducible: `pytest tests/test_starter_defects.py -v`.
"""
import sys

from conftest import ROOT, SEED

sys.path.insert(0, str(ROOT / "starter"))
import alert_utils  # noqa: E402


def episodes_for(truck, min_minutes):
    rows = [r for r in alert_utils.load_readings(SEED) if r["truck_id"] == truck]
    return alert_utils.find_alertable_episodes(rows, min_duration_minutes=min_minutes)


def test_starter_misses_t04_because_it_counts_readings():
    assert episodes_for("T-04", 20) == []          # real duration is 20 min
    (ep,) = episodes_for("T-04", 15)
    assert alert_utils.episode_duration_minutes(ep) == 15   # wrong: timestamps say 20


def test_starter_misses_t05_because_it_does_not_sort():
    assert episodes_for("T-05", 20) == []          # same data as T-01, which it does catch
    assert len(episodes_for("T-01", 20)) == 1
    (frag,) = episodes_for("T-05", 15)
    assert frag[0]["timestamp"].endswith("08:30:00")  # true start is 08:10
