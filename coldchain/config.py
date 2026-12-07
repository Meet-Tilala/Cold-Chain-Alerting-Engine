"""Cargo profiles: every alerting threshold, loaded from YAML (R4)."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import timedelta
from pathlib import Path

import yaml

DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent.parent / "config" / "profiles.yaml"


@dataclass(frozen=True)
class Profile:
    name: str = "pharma"
    description: str = ""
    max_temp_c: float = 8.0
    min_duration_min: float = 15
    max_gap_min: float = 10
    silence_min: float = 10
    clear_temp_c: float = 7.5
    clear_duration_min: float = 10
    critical_temp_c: float = 10.0
    critical_consecutive: int = 2
    critical_duration_min: float = 60
    expected_interval_min: float = 5
    # Too cold (freezing). Set min_temp_c to null in YAML to switch it off.
    min_temp_c: float | None = 2.0
    clear_low_temp_c: float = 2.5
    critical_low_temp_c: float = 0.0

    def __post_init__(self) -> None:
        if self.min_temp_c is not None:
            if not self.critical_low_temp_c < self.min_temp_c <= self.clear_low_temp_c:
                raise ValueError(f"profile {self.name}: need critical_low_temp_c < min_temp_c <= clear_low_temp_c")
            if self.clear_low_temp_c >= self.clear_temp_c:
                raise ValueError(f"profile {self.name}: clear_low_temp_c must be < clear_temp_c")
        if self.clear_temp_c > self.max_temp_c:
            raise ValueError(f"profile {self.name}: clear_temp_c must be <= max_temp_c")
        if self.critical_temp_c <= self.max_temp_c:
            raise ValueError(f"profile {self.name}: critical_temp_c must be > max_temp_c")
        if self.critical_consecutive < 1:
            raise ValueError(f"profile {self.name}: critical_consecutive must be >= 1")
        for f in ("min_duration_min", "max_gap_min", "silence_min", "clear_duration_min",
                  "critical_duration_min", "expected_interval_min"):
            if getattr(self, f) <= 0:
                raise ValueError(f"profile {self.name}: {f} must be > 0")

    # timedelta helpers keep the engine free of unit conversions
    @property
    def min_duration(self) -> timedelta:
        return timedelta(minutes=self.min_duration_min)

    @property
    def max_gap(self) -> timedelta:
        return timedelta(minutes=self.max_gap_min)

    @property
    def silence(self) -> timedelta:
        return timedelta(minutes=self.silence_min)

    @property
    def clear_duration(self) -> timedelta:
        return timedelta(minutes=self.clear_duration_min)

    @property
    def critical_duration(self) -> timedelta:
        return timedelta(minutes=self.critical_duration_min)

    @property
    def expected_interval(self) -> timedelta:
        return timedelta(minutes=self.expected_interval_min)


@dataclass(frozen=True)
class Config:
    profiles: dict[str, Profile]
    trucks: dict[str, str] = field(default_factory=dict)
    unknown_truck_profile: str = "pharma"

    def profile_for(self, truck_id: str) -> Profile:
        """Profile for a truck; unknown trucks get the fail-safe profile (A12)."""
        return self.profiles[self.trucks.get(truck_id, self.unknown_truck_profile)]


_PROFILE_KEYS = {f.name for f in fields(Profile)} - {"name"}


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path) if path else DEFAULT_PROFILE_PATH
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    profiles = {}
    for name, values in (raw.get("profiles") or {}).items():
        unknown = set(values or {}) - _PROFILE_KEYS
        if unknown:
            raise ValueError(f"profile {name}: unknown keys {sorted(unknown)}")
        profiles[name] = Profile(name=name, **(values or {}))
    if not profiles:
        profiles = {"pharma": Profile()}
    trucks = {str(k): str(v) for k, v in (raw.get("trucks") or {}).items()}
    fallback = raw.get("unknown_truck_profile", "pharma")
    for truck, prof in list(trucks.items()) + [("<unknown>", fallback)]:
        if prof not in profiles:
            raise ValueError(f"truck {truck} maps to missing profile {prof!r}")
    return Config(profiles=profiles, trucks=trucks, unknown_truck_profile=fallback)


def default_config() -> Config:
    """Built-in defaults (the pharma profile) when no YAML is given."""
    return Config(profiles={"pharma": Profile()})
