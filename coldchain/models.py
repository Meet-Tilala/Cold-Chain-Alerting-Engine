"""Plain data types shared by the engine, ingest, store and API."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class TruckState(str, Enum):
    OK = "OK"
    PENDING = "PENDING"
    ALERTING = "ALERTING"
    RECOVERING = "RECOVERING"
    SENSOR_SILENT = "SENSOR_SILENT"


class AlertType(str, Enum):
    TEMP_EXCURSION = "TEMP_EXCURSION"   # too warm (the design's main alert)
    TEMP_LOW = "TEMP_LOW"               # too cold / freezing risk
    SENSOR_SILENT = "SENSOR_SILENT"


class Severity(str, Enum):
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AlertStatus(str, Enum):
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"


@dataclass(frozen=True, order=True)
class Reading:
    """One validated sensor reading. `ts` is always timezone-aware UTC."""

    ts: datetime
    truck_id: str
    temperature_c: float
    humidity_pct: float | None = None

    def to_dict(self) -> dict:
        return {
            "truck_id": self.truck_id,
            "timestamp": self.ts.isoformat(),
            "temperature_c": self.temperature_c,
            "humidity_pct": self.humidity_pct,
        }


@dataclass
class Alert:
    """One alert per episode. Updated in place, never duplicated."""

    alert_id: str
    truck_id: str
    type: AlertType
    severity: Severity
    status: AlertStatus
    started_at: datetime            # first hot reading (or last reading before silence)
    fired_at: datetime              # when the rule was met and the alert opened
    last_violation_at: datetime     # last hot reading (or end of silence so far)
    resolved_at: datetime | None = None
    peak_c: float | None = None
    duration_min: float = 0.0
    reading_count: int = 0
    bridged_gaps: list[datetime] = field(default_factory=list)  # timestamps of missing readings
    evidence: list[Reading] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)  # OPENED / ESCALATED / RESOLVED history
    rule: str = ""
    reason: str = ""
    summary: str = ""

    def to_dict(self) -> dict:
        def iso(d: datetime | None) -> str | None:
            return d.isoformat() if d else None

        return {
            "alert_id": self.alert_id,
            "truck_id": self.truck_id,
            "type": self.type.value,
            "severity": self.severity.value,
            "status": self.status.value,
            "started_at": iso(self.started_at),
            "fired_at": iso(self.fired_at),
            "last_violation_at": iso(self.last_violation_at),
            "resolved_at": iso(self.resolved_at),
            "peak_c": self.peak_c,
            "duration_min": self.duration_min,
            "reading_count": self.reading_count,
            "bridged_gaps": [iso(g) for g in self.bridged_gaps],
            "rule": self.rule,
            "reason": self.reason,
            "summary": self.summary,
            "events": self.events,
            "evidence": [r.to_dict() for r in self.evidence],
        }


@dataclass
class SuppressedEpisode:
    """A hot spell that ended before it met the rule (a blip). Kept for the 'why' report."""

    truck_id: str
    started_at: datetime
    ended_at: datetime
    peak_c: float
    duration_min: float
    reading_count: int
    reason: str


@dataclass
class TruckResult:
    """Everything the engine concludes about one truck."""

    truck_id: str
    profile_name: str
    state: TruckState
    last_seen: datetime | None
    reading_count: int
    alerts: list[Alert] = field(default_factory=list)
    suppressed: list[SuppressedEpisode] = field(default_factory=list)
    # Snapshot of the internal state machine, cached in truck_state by the v2 store.
    episode_start: datetime | None = None
    last_violation_ts: datetime | None = None
    recovery_start: datetime | None = None
    peak_c: float | None = None
    open_alert_id: str | None = None
    verdict: str = ""
