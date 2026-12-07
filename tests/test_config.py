"""Cargo profiles (R4): thresholds come from YAML, not code."""
import pytest
from conftest import series

from coldchain.config import Profile, load_config
from coldchain.engine import evaluate_truck


def test_seed_trucks_use_pharma(config):
    assert config.profile_for("T-01").name == "pharma"


def test_unknown_truck_gets_the_strictest_profile(config):
    assert config.profile_for("NEW-99").name == config.unknown_truck_profile == "pharma"


def test_grocery_profile_changes_the_answer(config):
    readings = series([(m, 6.0) for m in range(0, 25, 5)])
    assert evaluate_truck("X-1", readings, config.profiles["pharma"]).alerts == []
    assert len(evaluate_truck("X-1", readings, config.profiles["grocery_chilled"]).alerts) == 1


def test_override_from_yaml(tmp_path):
    f = tmp_path / "p.yaml"
    f.write_text("profiles:\n  strict:\n    min_duration_min: 20\nunknown_truck_profile: strict\n")
    p = load_config(f).profile_for("any")
    assert p.min_duration_min == 20 and p.max_temp_c == 8.0
    # 15 min is no longer enough
    assert evaluate_truck("X-1", series([(0, 9), (5, 9), (10, 9), (15, 9)]), p).alerts == []


def test_bad_profiles_are_refused(tmp_path):
    f = tmp_path / "p.yaml"
    f.write_text("profiles:\n  x:\n    max_temp_cc: 8\n")
    with pytest.raises(ValueError, match="unknown keys"):
        load_config(f)
    with pytest.raises(ValueError):
        Profile(clear_temp_c=9.0)
    f.write_text("profiles:\n  x: {}\ntrucks:\n  T-1: missing\nunknown_truck_profile: x\n")
    with pytest.raises(ValueError, match="missing profile"):
        load_config(f)
