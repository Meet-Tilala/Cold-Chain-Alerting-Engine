"""Glue between ingest, engine, summary and store, used by the REST API.

Every change to a truck is handled the same way: store the readings, then replay
that truck from its stored history (the engine is a pure function), then save the
result. A late or out-of-order reading therefore needs no special code path.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .config import Config
from .engine import evaluate_truck
from .ingest import Rejected, validate_record
from .models import Reading
from .store import Store
from .summary import add_summaries

log = logging.getLogger("coldchain.service")


class ColdChainService:
    def __init__(self, store: Store, config: Config, watch_silence: bool = True):
        self.store = store
        self.config = config
        self.watch_silence = watch_silence
        self.stats = {"readings_accepted": 0, "readings_duplicate": 0, "readings_rejected": 0,
                      "data_conflicts": 0, "replays": 0}

    def _as_of(self) -> datetime | None:
        # In live mode silence is judged against the wall clock; in replay mode it is not.
        return datetime.now(timezone.utc) if self.watch_silence else None

    def ingest(self, records: list[Any]) -> dict:
        valid: list[Reading] = []
        rejected: list[Rejected] = []
        now = datetime.now(timezone.utc)
        for i, rec in enumerate(records):
            try:
                valid.append(validate_record(rec, now))
            except ValueError as exc:
                rejected.append(Rejected(i, rec, str(exc)))
                truck = rec.get("truck_id") if isinstance(rec, dict) else None
                log.warning("reading rejected",
                            extra={"event": "REJECTED", "index": i, "reason": str(exc), "truck_id": truck})
        with self.store.transaction() as conn:
            counts = self.store.upsert_readings(conn, valid)
            trucks = sorted({r.truck_id for r in valid})
            transitions = [t for truck in trucks for t in self._replay(conn, truck)]
        self.stats["readings_accepted"] += counts["accepted"]
        self.stats["readings_duplicate"] += counts["duplicates"]
        self.stats["readings_rejected"] += len(rejected)
        self.stats["data_conflicts"] += len(counts["conflicts"])
        self._log_transitions(transitions)
        return {
            "accepted": counts["accepted"],
            "duplicates": counts["duplicates"],
            "conflicts": counts["conflicts"],
            "rejected": [{"index": r.index, "reason": r.reason} for r in rejected],
            "trucks_evaluated": trucks,
            "alert_events": [{"event": t["event"], "alert_id": t["alert"].alert_id,
                              "severity": t["alert"].severity.value, "summary": t["alert"].summary}
                             for t in transitions],
        }

    def _replay(self, conn, truck_id: str) -> list[dict]:
        profile = self.config.profile_for(truck_id)
        result = evaluate_truck(truck_id, self.store.readings_for_conn(conn, truck_id), profile, self._as_of())
        add_summaries(result.alerts, profile)
        self.stats["replays"] += 1
        return self.store.save_result(conn, result)

    def rebuild_all(self) -> int:
        """Rebuild every truck's state from stored readings (start-up, and the silence watchdog)."""
        trucks = self.store.truck_ids()
        with self.store.transaction() as conn:
            transitions = [t for truck in trucks for t in self._replay(conn, truck)]
        self._log_transitions(transitions)
        return len(trucks)

    @staticmethod
    def _log_transitions(transitions: list[dict]) -> None:
        for t in transitions:
            a = t["alert"]
            log.info(a.summary, extra={"event": t["event"], "truck_id": a.truck_id, "alert_id": a.alert_id,
                                       "severity": a.severity.value, "reason": a.reason})
