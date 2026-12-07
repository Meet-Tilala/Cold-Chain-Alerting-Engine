"""Validate, dedupe and sort raw readings (A8 to A10, R6).

Nothing here assumes the input is ordered, unique or clean.
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import Reading

log = logging.getLogger("coldchain.ingest")

TRUCK_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,32}$")
TEMP_MIN_C, TEMP_MAX_C = -40.0, 60.0
HUMIDITY_MIN, HUMIDITY_MAX = 0.0, 100.0
MAX_FUTURE_SKEW = timedelta(minutes=5)


@dataclass
class Rejected:
    index: int
    record: Any
    reason: str

    def to_dict(self) -> dict:
        return {"index": self.index, "reason": self.reason, "record": self.record}


@dataclass
class IngestResult:
    """Readings grouped per truck, sorted by time, plus what was dropped and why."""

    by_truck: dict[str, list[Reading]] = field(default_factory=dict)
    rejected: list[Rejected] = field(default_factory=list)
    duplicates: int = 0
    conflicts: list[dict] = field(default_factory=list)

    @property
    def accepted(self) -> int:
        return sum(len(v) for v in self.by_truck.values())


def parse_timestamp(value: Any) -> datetime:
    """ISO-8601 to aware UTC. A timestamp without a zone is taken as UTC (A9)."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be an ISO-8601 string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        ts = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"timestamp {value!r} is not ISO-8601") from exc
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return float(value)


def validate_record(record: Any, now: datetime | None = None) -> Reading:
    """Turn one raw record into a Reading, or raise ValueError with the reason."""
    if not isinstance(record, dict):
        raise ValueError("record must be an object")
    truck_id = record.get("truck_id")
    if not isinstance(truck_id, str) or not TRUCK_ID_RE.match(truck_id):
        raise ValueError("truck_id must match [A-Za-z0-9-]{1,32}")
    ts = parse_timestamp(record.get("timestamp"))
    now = now or datetime.now(timezone.utc)
    if ts > now + MAX_FUTURE_SKEW:
        raise ValueError("timestamp is more than 5 min in the future")
    if "temperature_c" not in record:
        raise ValueError("temperature_c is required")
    temp = _number(record["temperature_c"], "temperature_c")
    if not TEMP_MIN_C <= temp <= TEMP_MAX_C:
        raise ValueError(f"temperature_c {temp} outside {TEMP_MIN_C} to {TEMP_MAX_C} (sensor fault)")
    humidity = record.get("humidity_pct")
    if humidity is not None:
        humidity = _number(humidity, "humidity_pct")
        if not HUMIDITY_MIN <= humidity <= HUMIDITY_MAX:
            raise ValueError(f"humidity_pct {humidity} outside 0 to 100 (sensor fault)")
    return Reading(ts=ts, truck_id=truck_id, temperature_c=temp, humidity_pct=humidity)


def merge_duplicate(kept: Reading, new: Reading) -> tuple[Reading, bool]:
    """Resolve two readings for the same (truck_id, ts).

    Returns (winner, is_conflict). Identical readings are a harmless retry; a
    conflicting pair keeps the higher temperature (A8, safety first).
    """
    if (kept.temperature_c, kept.humidity_pct) == (new.temperature_c, new.humidity_pct):
        return kept, False
    winner = new if new.temperature_c > kept.temperature_c else kept
    return winner, True


def ingest(records: Iterable[Any], now: datetime | None = None) -> IngestResult:
    """Validate every record, drop or merge duplicates, then sort each truck by time."""
    result = IngestResult()
    seen: dict[tuple[str, datetime], Reading] = {}
    for index, record in enumerate(records):
        try:
            reading = validate_record(record, now)
        except ValueError as exc:
            result.rejected.append(Rejected(index, record, str(exc)))
            log.warning("reading rejected", extra={"event": "REJECTED", "index": index, "reason": str(exc)})
            continue
        key = (reading.truck_id, reading.ts)
        if key in seen:
            winner, conflict = merge_duplicate(seen[key], reading)
            if conflict:
                info = {
                    "truck_id": reading.truck_id,
                    "timestamp": reading.ts.isoformat(),
                    "values_c": sorted([seen[key].temperature_c, reading.temperature_c]),
                    "kept_c": winner.temperature_c,
                }
                result.conflicts.append(info)
                log.warning("conflicting duplicate, kept higher temperature",
                            extra={"event": "DATA_CONFLICT", **info})
            else:
                result.duplicates += 1
            seen[key] = winner
            continue
        seen[key] = reading

    grouped: dict[str, list[Reading]] = defaultdict(list)
    for reading in seen.values():
        grouped[reading.truck_id].append(reading)
    result.by_truck = {truck: sorted(rs, key=lambda r: r.ts) for truck, rs in sorted(grouped.items())}
    return result


def load_records(path: str | Path) -> list[Any]:
    """Read a JSON file shaped like the starter kit: {"readings": [...]} or a bare list."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("readings", [])
    if not isinstance(data, list):
        raise ValueError("expected a list of readings or {\"readings\": [...]}")
    return data
