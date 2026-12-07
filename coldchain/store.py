"""SQLite store: readings, truck_state and alerts (design Appendix C).

- readings has PRIMARY KEY (truck_id, ts): retries are idempotent and duplicates
  are resolved with the same rule as batch ingest (keep the higher temperature).
- alerts has a partial UNIQUE index so at most one alert per truck and type is OPEN.
- truck_state is a cache of the engine's result and can always be rebuilt by replay.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .models import Alert, Reading, TruckResult

log = logging.getLogger("coldchain.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    truck_id      TEXT NOT NULL,
    ts            TEXT NOT NULL,           -- ISO-8601 UTC
    temperature_c REAL NOT NULL,
    humidity_pct  REAL,
    received_at   TEXT NOT NULL,
    PRIMARY KEY (truck_id, ts)
);
CREATE TABLE IF NOT EXISTS truck_state (
    truck_id          TEXT PRIMARY KEY,
    profile           TEXT NOT NULL,
    state             TEXT NOT NULL,
    episode_start     TEXT,
    last_violation_ts TEXT,
    recovery_start    TEXT,
    last_seen_ts      TEXT,
    peak_c            REAL,
    open_alert_id     TEXT,
    verdict           TEXT,
    updated_at        TEXT NOT NULL,
    suppressed_json   TEXT NOT NULL DEFAULT '[]'   -- blips ignored on purpose, for the dashboard
);
CREATE TABLE IF NOT EXISTS alerts (
    id                TEXT PRIMARY KEY,
    truck_id          TEXT NOT NULL,
    type              TEXT NOT NULL,       -- TEMP_EXCURSION | TEMP_LOW | SENSOR_SILENT
    severity          TEXT NOT NULL,       -- WARNING | CRITICAL
    status            TEXT NOT NULL,       -- OPEN | RESOLVED
    started_at        TEXT NOT NULL,
    fired_at          TEXT NOT NULL,
    last_violation_at TEXT,
    resolved_at       TEXT,
    peak_c            REAL,
    duration_min      REAL,
    reading_count     INTEGER,
    reason            TEXT,
    summary           TEXT,
    detail_json       TEXT NOT NULL,       -- full alert incl. evidence and events
    updated_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_alert_per_truck_and_type
    ON alerts (truck_id, type) WHERE status = 'OPEN';
CREATE INDEX IF NOT EXISTS alerts_by_status ON alerts (status, truck_id);
"""


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(truck_state)")}
            if "suppressed_json" not in cols:   # database created by v2.0
                self._conn.execute("ALTER TABLE truck_state ADD COLUMN suppressed_json TEXT NOT NULL DEFAULT '[]'")

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def transaction(self):
        """One transaction per batch: nothing is partially applied."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def ping(self) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1").fetchone()[0] == 1

    # ------------------------------------------------------------------ readings

    def upsert_readings(self, conn: sqlite3.Connection, readings: list[Reading]) -> dict:
        """Insert readings; same values = duplicate, different values = conflict (keep higher)."""
        accepted, duplicates, conflicts = 0, 0, []
        received = _now()
        for r in readings:
            ts = r.ts.isoformat()
            row = conn.execute("SELECT temperature_c, humidity_pct FROM readings WHERE truck_id=? AND ts=?",
                               (r.truck_id, ts)).fetchone()
            if row is None:
                conn.execute("INSERT INTO readings VALUES (?,?,?,?,?)",
                             (r.truck_id, ts, r.temperature_c, r.humidity_pct, received))
                accepted += 1
            elif (row["temperature_c"], row["humidity_pct"]) == (r.temperature_c, r.humidity_pct):
                duplicates += 1
            else:
                kept = max(row["temperature_c"], r.temperature_c)
                if r.temperature_c > row["temperature_c"]:
                    conn.execute("UPDATE readings SET temperature_c=?, humidity_pct=?, received_at=? "
                                 "WHERE truck_id=? AND ts=?",
                                 (r.temperature_c, r.humidity_pct, received, r.truck_id, ts))
                info = {"truck_id": r.truck_id, "timestamp": ts,
                        "values_c": sorted([row["temperature_c"], r.temperature_c]), "kept_c": kept}
                conflicts.append(info)
                log.warning("conflicting duplicate, kept higher temperature", extra={"event": "DATA_CONFLICT", **info})
        return {"accepted": accepted, "duplicates": duplicates, "conflicts": conflicts}

    def readings_for(self, truck_id: str) -> list[Reading]:
        with self._lock:
            return self.readings_for_conn(self._conn, truck_id)

    @staticmethod
    def readings_for_conn(conn: sqlite3.Connection, truck_id: str) -> list[Reading]:
        rows = conn.execute("SELECT * FROM readings WHERE truck_id=? ORDER BY ts", (truck_id,)).fetchall()
        return [Reading(ts=datetime.fromisoformat(r["ts"]), truck_id=r["truck_id"],
                        temperature_c=r["temperature_c"], humidity_pct=r["humidity_pct"]) for r in rows]

    def truck_ids(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT DISTINCT truck_id FROM readings ORDER BY truck_id")]

    def counts(self) -> dict:
        with self._lock:
            c = self._conn
            return {
                "readings": c.execute("SELECT COUNT(*) FROM readings").fetchone()[0],
                "trucks": c.execute("SELECT COUNT(*) FROM truck_state").fetchone()[0],
                "alerts_open": {r[0]: r[1] for r in c.execute(
                    "SELECT severity, COUNT(*) FROM alerts WHERE status='OPEN' GROUP BY severity")},
            }

    # ------------------------------------------------------------------ engine results

    def save_result(self, conn: sqlite3.Connection, result: TruckResult) -> list[dict]:
        """Replace one truck's cached state and alerts with a fresh replay.

        Returns the alert transitions (OPENED, ESCALATED, RESOLVED) compared with
        what was stored, so callers can log or notify exactly once.
        """
        old = {r["id"]: dict(r) for r in conn.execute(
            "SELECT id, status, severity FROM alerts WHERE truck_id=?", (result.truck_id,))}
        new_ids = {a.alert_id for a in result.alerts}
        stale = [i for i in old if i not in new_ids]
        if stale:   # e.g. a late reading moved an episode start: the replay is the truth
            conn.executemany("DELETE FROM alerts WHERE id=?", [(i,) for i in stale])
        # resolve-before-open ordering keeps the one-open-alert index happy
        for a in sorted(result.alerts, key=lambda a: a.status.value != "RESOLVED"):
            conn.execute(
                """INSERT INTO alerts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET severity=excluded.severity, status=excluded.status,
                     last_violation_at=excluded.last_violation_at, resolved_at=excluded.resolved_at,
                     peak_c=excluded.peak_c, duration_min=excluded.duration_min,
                     reading_count=excluded.reading_count, reason=excluded.reason, summary=excluded.summary,
                     detail_json=excluded.detail_json, updated_at=excluded.updated_at""",
                (a.alert_id, a.truck_id, a.type.value, a.severity.value, a.status.value, _iso(a.started_at),
                 _iso(a.fired_at), _iso(a.last_violation_at), _iso(a.resolved_at), a.peak_c, a.duration_min,
                 a.reading_count, a.reason, a.summary, json.dumps(a.to_dict()), _now()))
        conn.execute(
            """INSERT INTO truck_state VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(truck_id) DO UPDATE SET profile=excluded.profile, state=excluded.state,
                 episode_start=excluded.episode_start, last_violation_ts=excluded.last_violation_ts,
                 recovery_start=excluded.recovery_start, last_seen_ts=excluded.last_seen_ts,
                 peak_c=excluded.peak_c, open_alert_id=excluded.open_alert_id, verdict=excluded.verdict,
                 updated_at=excluded.updated_at, suppressed_json=excluded.suppressed_json""",
            (result.truck_id, result.profile_name, result.state.value, _iso(result.episode_start),
             _iso(result.last_violation_ts), _iso(result.recovery_start), _iso(result.last_seen), result.peak_c,
             result.open_alert_id, result.verdict, _now(),
             json.dumps([{"started_at": _iso(x.started_at), "ended_at": _iso(x.ended_at), "peak_c": x.peak_c,
                          "duration_min": x.duration_min, "reason": x.reason} for x in result.suppressed])))
        return _transitions(old, result.alerts)

    def list_alerts(self, status: str | None = None, truck_id: str | None = None,
                    type_: str | None = None, limit: int = 200) -> list[dict]:
        sql, args = "SELECT detail_json FROM alerts WHERE 1=1", []
        for col, val in (("status", status), ("truck_id", truck_id), ("type", type_)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        sql += " ORDER BY fired_at DESC, id LIMIT ?"
        args.append(limit)
        with self._lock:
            return [json.loads(r[0]) for r in self._conn.execute(sql, args)]

    def truck(self, truck_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM truck_state WHERE truck_id=?", (truck_id,)).fetchone()
            latest = self._conn.execute("SELECT ts, temperature_c, humidity_pct FROM readings WHERE truck_id=? "
                                        "ORDER BY ts DESC LIMIT 1", (truck_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["suppressed"] = json.loads(out.pop("suppressed_json") or "[]")
        out["latest_reading"] = dict(latest) if latest else None
        return out

    def trucks(self) -> list[dict]:
        """Every truck with its state and latest reading (one query, for the fleet view)."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT s.truck_id, s.profile, s.state, s.last_seen_ts, s.open_alert_id, s.verdict,
                          r.temperature_c AS latest_temperature_c, r.humidity_pct AS latest_humidity_pct,
                          (SELECT COUNT(*) FROM readings x WHERE x.truck_id = s.truck_id) AS reading_count
                   FROM truck_state s
                   LEFT JOIN readings r ON r.truck_id = s.truck_id AND r.ts = s.last_seen_ts
                   ORDER BY s.truck_id""").fetchall()
        return [dict(r) for r in rows]

    def reset(self) -> None:
        """Delete everything (demo mode only)."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM alerts")
            conn.execute("DELETE FROM truck_state")
            conn.execute("DELETE FROM readings")


def _transitions(old: dict[str, dict], alerts: list[Alert]) -> list[dict]:
    out = []
    for a in alerts:
        before = old.get(a.alert_id)
        if before is None:
            if a.status.value == "OPEN":
                out.append({"event": "ALERT_OPENED", "alert": a})
            else:
                out.append({"event": "ALERT_OPENED_AND_RESOLVED", "alert": a})
        else:
            if before["severity"] != a.severity.value:
                out.append({"event": "ALERT_ESCALATED", "alert": a})
            if before["status"] != a.status.value and a.status.value == "RESOLVED":
                out.append({"event": "ALERT_RESOLVED", "alert": a})
    return out
