"""One-line, plain-English alert summary for ops (bonus track, R10).

The summary is built from a fixed template, so it works offline and never
depends on a third-party API. It describes an alert; it never decides one.

An LLM rewrite is future work: LLM_API_KEY exists in .env.example only as a
placeholder and is not read by the code.
"""
from __future__ import annotations

from .config import Profile
from .engine import fmt_c, fmt_min, fmt_time
from .models import Alert, AlertStatus, AlertType, Severity

_ACTION = {
    AlertType.TEMP_EXCURSION: "check the reefer unit, setpoint and door seals",
    AlertType.TEMP_LOW: "check the reefer setpoint and heating mode; frozen pharma may be unusable",
    AlertType.SENSOR_SILENT: "check the sensor gateway and the truck's connectivity",
}

MAX_LEN = 280


def template_summary(alert: Alert, profile: Profile) -> str:
    t = alert.truck_id
    urgent = "URGENT: " if alert.severity == Severity.CRITICAL and alert.status == AlertStatus.OPEN else ""
    if alert.type == AlertType.SENSOR_SILENT:
        if alert.status == AlertStatus.RESOLVED:
            text = (f"Truck {t} sent no data for {fmt_min(alert.duration_min)} from {fmt_time(alert.started_at)} "
                    f"until {fmt_time(alert.resolved_at)}; data has resumed.")
        else:
            text = (f"{urgent}Truck {t} has sent no temperature data since {fmt_time(alert.started_at)} "
                    f"({fmt_min(alert.duration_min)}); {_ACTION[alert.type]}.")
        return text[:MAX_LEN]

    warm = alert.type == AlertType.TEMP_EXCURSION
    limit = profile.max_temp_c if warm else profile.min_temp_c
    side, extreme = ("above", "peaking at") if warm else ("below", "dropping to")
    if alert.status == AlertStatus.RESOLVED:
        text = (f"Truck {t} was {side} the safe limit of {fmt_c(limit)} for {fmt_min(alert.duration_min)} "
                f"({extreme} {fmt_c(alert.peak_c)}) and recovered at {fmt_time(alert.resolved_at)}; "
                f"review the cargo before delivery.")
    elif alert.events and alert.events[-1]["event"] == "RECOVERY_STARTED":
        clear = fmt_min(profile.clear_duration_min)
        text = (f"{urgent}Truck {t} was {side} the safe limit of {fmt_c(limit)} for "
                f"{fmt_min(alert.duration_min)} from {fmt_time(alert.started_at)}, "
                f"{extreme} {fmt_c(alert.peak_c)}; it is now recovering, "
                f"and the alert stays open until it holds a safe temperature for {clear}.")
    else:
        text = (f"{urgent}Truck {t} has been {side} the safe limit of {fmt_c(limit)} for "
                f"{fmt_min(alert.duration_min)} since {fmt_time(alert.started_at)}, {extreme} "
                f"{fmt_c(alert.peak_c)}; {_ACTION[alert.type]}.")
    return text[:MAX_LEN]


def add_summaries(alerts: list[Alert], profile: Profile) -> None:
    for a in alerts:
        a.summary = template_summary(a, profile)
