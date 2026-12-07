from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from coldchain.config import Profile, load_config  # noqa: E402
from coldchain.ingest import ingest, load_records  # noqa: E402
from coldchain.models import Reading  # noqa: E402

SEED = ROOT / "data" / "sensor_readings.json"
PROFILES = ROOT / "config" / "profiles.yaml"
T0 = datetime(2026, 7, 20, 8, 0, tzinfo=timezone.utc)


def series(points, truck="X-1", t0=T0):
    """points: [(minutes_after_t0, temperature_c), ...] -> list[Reading]."""
    return [Reading(ts=t0 + timedelta(minutes=m), truck_id=truck, temperature_c=float(c), humidity_pct=50.0)
            for m, c in points]


@pytest.fixture
def pharma() -> Profile:
    return Profile()


@pytest.fixture(scope="session")
def config():
    return load_config(PROFILES)


@pytest.fixture(scope="session")
def seed():
    return ingest(load_records(SEED))
