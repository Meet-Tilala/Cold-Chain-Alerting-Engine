"""Property: any arrival order of the same readings gives identical alerts (R6)."""
from conftest import series
from hypothesis import given, settings
from hypothesis import strategies as st

from coldchain.config import Profile
from coldchain.engine import evaluate_all, evaluate_truck
from coldchain.ingest import ingest


def snapshot(result):
    return [a.to_dict() for a in result.alerts], result.state, [s.reason for s in result.suppressed]


@settings(max_examples=50, deadline=None)
@given(st.randoms(use_true_random=False))
def test_shuffling_the_seed_file_changes_nothing(config, rnd):
    from conftest import SEED

    from coldchain.ingest import load_records
    rows = load_records(SEED)
    baseline = [snapshot(t) for t in evaluate_all(ingest(rows).by_truck, config)]
    shuffled = list(rows)
    rnd.shuffle(shuffled)
    assert [snapshot(t) for t in evaluate_all(ingest(shuffled).by_truck, config)] == baseline


temps = st.floats(min_value=-3, max_value=12, allow_nan=False).map(lambda x: round(x, 1))
steps = st.sampled_from([3, 5, 5, 5, 7, 10, 12, 20])


@settings(max_examples=200, deadline=None)
@given(st.lists(st.tuples(steps, temps), min_size=1, max_size=40), st.randoms(use_true_random=False))
def test_any_order_gives_same_alerts_on_random_series(points, rnd):
    t, pts = 0, []
    for step, temp in points:
        t += step
        pts.append((t, temp))
    readings = series(pts)
    shuffled = list(readings)
    rnd.shuffle(shuffled)
    p = Profile()
    assert snapshot(evaluate_truck("X-1", readings, p)) == snapshot(evaluate_truck("X-1", shuffled, p))
    # invariant: at most one OPEN alert per type
    alerts = evaluate_truck("X-1", readings, p).alerts
    for kind in {a.type for a in alerts}:
        assert sum(a.type == kind and a.status.value == "OPEN" for a in alerts) <= 1
