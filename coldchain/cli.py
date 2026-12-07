"""Command line report: "here is what I would alert on, and why" (R7).

    python -m coldchain run data/sensor_readings.json --profile config/profiles.yaml --format table
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone

from .config import load_config
from .engine import evaluate_all, fmt_c, fmt_time
from .ingest import IngestResult, ingest, load_records, parse_timestamp
from .models import AlertStatus, AlertType, TruckResult
from .summary import add_summaries


def resolve_as_of(value: str, result: IngestResult) -> datetime | None:
    """'data' = latest reading in the file (replay mode), 'now' = wall clock, else an ISO time."""
    if value == "now":
        return datetime.now(timezone.utc)
    if value == "data":
        stamps = [rs[-1].ts for rs in result.by_truck.values() if rs]
        return max(stamps) if stamps else None
    return parse_timestamp(value)


def build_report(path: str, profile_path: str | None, as_of: str = "data") -> dict:
    config = load_config(profile_path)
    ingested = ingest(load_records(path))
    when = resolve_as_of(as_of, ingested)
    trucks = evaluate_all(ingested.by_truck, config, when)
    for t in trucks:
        add_summaries(t.alerts, config.profile_for(t.truck_id))
    return {
        "source": path,
        "as_of": when.isoformat() if when else None,
        "data_quality": {
            "accepted": ingested.accepted,
            "rejected": [r.to_dict() for r in ingested.rejected],
            "exact_duplicates_dropped": ingested.duplicates,
            "conflicting_duplicates": ingested.conflicts,
        },
        "trucks": trucks,
    }


def _truck_json(t: TruckResult) -> dict:
    return {
        "truck_id": t.truck_id,
        "profile": t.profile_name,
        "state": t.state.value,
        "last_seen": t.last_seen.isoformat() if t.last_seen else None,
        "readings": t.reading_count,
        "verdict": t.verdict,
        "alerts": [a.to_dict() for a in t.alerts],
        "suppressed": [
            {"started_at": s.started_at.isoformat(), "ended_at": s.ended_at.isoformat(),
             "peak_c": s.peak_c, "duration_min": s.duration_min, "reason": s.reason}
            for s in t.suppressed
        ],
    }


def to_json(report: dict) -> str:
    out = dict(report)
    out["trucks"] = [_truck_json(t) for t in report["trucks"]]
    alerts = [a for t in out["trucks"] for a in t["alerts"]]
    out["alert_count"] = len(alerts)
    return json.dumps(out, indent=2, ensure_ascii=False)


def to_table(report: dict, show_evidence: bool = True) -> str:
    dq = report["data_quality"]
    trucks: list[TruckResult] = report["trucks"]
    alerts = [a for t in trucks for a in t.alerts]
    lines = [
        "COLD-CHAIN ALERT REPORT",
        f"Source: {report['source']}   Evaluated as of: {report['as_of']} (UTC)",
        f"Readings accepted: {dq['accepted']}   rejected: {len(dq['rejected'])}   "
        f"exact duplicates dropped: {dq['exact_duplicates_dropped']}   "
        f"conflicting duplicates: {len(dq['conflicting_duplicates'])}",
    ]
    for r in dq["rejected"]:
        lines.append(f"  rejected row {r['index']}: {r['reason']}")
    for c in dq["conflicting_duplicates"]:
        lines.append(f"  DATA_CONFLICT {c['truck_id']} {c['timestamp']}: values {c['values_c']}, kept {c['kept_c']} °C")
    lines.append(f"Alerts: {len(alerts)} "
                 f"({sum(a.status == AlertStatus.OPEN for a in alerts)} open) across {len(trucks)} trucks")
    lines.append("")

    w = max([len("TRUCK")] + [len(t.truck_id) for t in trucks]) + 2
    header = f"{'TRUCK':<{w}}{'STATE':<15}{'ALERTS':<8}VERDICT"
    lines += [header, "-" * len(header)]
    for t in trucks:
        lines.append(f"{t.truck_id:<{w}}{t.state.value:<15}{len(t.alerts):<8}{t.verdict}")
    lines.append("")

    for t in trucks:
        lines.append(f"== {t.truck_id}  (profile {t.profile_name}, {t.reading_count} readings, "
                     f"last seen {fmt_time(t.last_seen) if t.last_seen else '-'})")
        if not t.alerts and not t.suppressed:
            lines.append(f"   {t.verdict}")
        for a in t.alerts:
            label = {AlertType.TEMP_EXCURSION: "TOO WARM", AlertType.TEMP_LOW: "TOO COLD"}.get(a.type, "SENSOR SILENT")
            lines.append(f"   [{a.severity.value}] {label} {a.status.value}  id={a.alert_id}")
            lines.append(f"   Why: {a.reason}")
            if a.summary:
                lines.append(f"   Summary: {a.summary}")
            if show_evidence and a.evidence:
                ev = ", ".join(f"{fmt_time(r.ts)} {fmt_c(r.temperature_c)}" for r in a.evidence)
                lines.append(f"   Evidence: {ev}")
            for e in a.events:
                lines.append(f"     {fmt_time(datetime.fromisoformat(e['at']))} {e['event']}: {e['detail']}")
        for s in t.suppressed:
            lines.append(f"   [no alert] {s.reason}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coldchain", description="Cold-chain alerting engine")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="evaluate a readings file and print what would alert, and why")
    run.add_argument("readings", help="JSON file: {\"readings\": [...]} or a list")
    run.add_argument("--profile", default=None, help="cargo profiles YAML (default: config/profiles.yaml)")
    run.add_argument("--format", choices=["table", "json"], default="table")
    run.add_argument("--as-of", default="data",
                     help="'data' (latest reading in the file, default), 'now', or an ISO time; "
                          "used for sensor-silence checks")
    run.add_argument("--no-evidence", action="store_true", help="hide the per-reading evidence lines")
    run.add_argument("-v", "--verbose", action="store_true", help="log rejected rows and data conflicts to stderr")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING if args.verbose else logging.ERROR, stream=sys.stderr,
                        format="%(levelname)s %(name)s %(message)s")

    try:
        report = build_report(args.readings, args.profile, args.as_of)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out = to_json(report) if args.format == "json" else to_table(report, not args.no_evidence)
    sys.stdout.write(out)
    return 0
