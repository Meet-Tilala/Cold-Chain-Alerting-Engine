"""Per-truck alert state machine (R1 to R3, R5, R6).

The engine is a pure function: (one truck's readings, its profile, as_of) -> alerts
and final state. It sorts its input itself, so any arrival order gives the same
answer, and a late reading is handled by re-running the truck (replay).

Each truck runs two independent excursion trackers with the same lifecycle:
too warm (TEMP_EXCURSION) and too cold (TEMP_LOW). Each moves
OK -> PENDING -> ALERTING -> RECOVERING -> OK. Silence (SENSOR_SILENT) is
tracked per truck. Durations are always measured by timestamps, never by
counting readings.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .config import Config, Profile
from .models import (
    Alert,
    AlertStatus,
    AlertType,
    Reading,
    Severity,
    SuppressedEpisode,
    TruckResult,
    TruckState,
)

# --------------------------------------------------------------------------- formatting


def minutes(delta: timedelta) -> float:
    return round(delta.total_seconds() / 60, 2)


def fmt_min(value: float) -> str:
    return f"{value:g} min"


def fmt_time(ts: datetime) -> str:
    return ts.strftime("%H:%M") if ts.second == 0 else ts.strftime("%H:%M:%S")


def fmt_c(value: float) -> str:
    return f"{value:.1f} °C"


def alert_id(truck_id: str, kind: AlertType, started_at: datetime) -> str:
    """Deterministic id, so replaying the same readings never creates a second alert."""
    return f"{truck_id}:{kind.value}:{started_at.strftime('%Y%m%dT%H%M%SZ')}"


# --------------------------------------------------------------------------- rules


@dataclass(frozen=True)
class Rule:
    """One direction of excursion. `sign` is +1 for too warm, -1 for too cold."""

    kind: AlertType
    sign: int
    limit_c: float          # breach when sign * (t - limit) > 0
    clear_c: float          # clear when sign * (t - clear) <= 0
    critical_c: float       # critical when sign * (t - critical) > 0
    word: str               # "above" / "below"
    clear_word: str         # "at or below" / "at or above"

    def breach(self, t: float) -> bool:
        return self.sign * (t - self.limit_c) > 0

    def cleared(self, t: float) -> bool:
        return self.sign * (t - self.clear_c) <= 0

    def critical(self, t: float) -> bool:
        return self.sign * (t - self.critical_c) > 0

    def worst(self, temps: Iterable[float]) -> float:
        return max(temps) if self.sign > 0 else min(temps)


def rules_for(p: Profile) -> list[Rule]:
    rules = [Rule(AlertType.TEMP_EXCURSION, +1, p.max_temp_c, p.clear_temp_c, p.critical_temp_c,
                  "above", "at or below")]
    if p.min_temp_c is not None:
        rules.append(Rule(AlertType.TEMP_LOW, -1, p.min_temp_c, p.clear_low_temp_c, p.critical_low_temp_c,
                          "below", "at or above"))
    return rules


@dataclass
class _Episode:
    """A run of out-of-range readings, with gaps of at most max_gap bridged."""

    start: datetime
    rule: Rule
    hits: list[Reading] = field(default_factory=list)
    bridged: list[datetime] = field(default_factory=list)

    @property
    def last_hit(self) -> datetime:
        return self.hits[-1].ts

    @property
    def peak(self) -> float:
        return self.rule.worst(r.temperature_c for r in self.hits)

    @property
    def duration(self) -> timedelta:
        return self.last_hit - self.start


# --------------------------------------------------------------------------- tracker


class _Tracker:
    """State machine for one rule on one truck."""

    def __init__(self, truck_id: str, profile: Profile, rule: Rule):
        self.truck_id = truck_id
        self.p = profile
        self.rule = rule
        self.state = TruckState.OK
        self.episode: _Episode | None = None
        self.alert: Alert | None = None             # the open alert for this rule, if any
        self.recovery_start: datetime | None = None
        self.consecutive_critical = 0
        self.alerts: list[Alert] = []
        self.suppressed: list[SuppressedEpisode] = []

    # ---- gap between two readings (A3)
    def on_gap(self, prev: Reading, reading: Reading) -> None:
        gap = reading.ts - prev.ts
        if gap > self.p.max_gap:
            self.consecutive_critical = 0
            if self.state == TruckState.PENDING:
                self._suppress(prev.ts, f"ended by {fmt_min(minutes(gap))} with no data "
                                        f"(more than {fmt_min(self.p.max_gap_min)}), before the rule was met")
            elif self.state == TruckState.RECOVERING:
                # [assumption] we cannot prove the truck stayed in range during the gap
                self._event(reading.ts, "RECOVERY_RESET",
                            f"{fmt_min(minutes(gap))} gap with no data; clear timer restarts")
                self.recovery_start = None
                self.state = TruckState.ALERTING
        elif self.episode is not None and gap > self.p.expected_interval * 1.5:
            t = prev.ts + self.p.expected_interval
            while t < reading.ts - self.p.expected_interval / 2:
                self.episode.bridged.append(t)
                t += self.p.expected_interval

    # ---- one reading
    def step(self, r: Reading) -> None:
        rule, t = self.rule, r.temperature_c
        hit = rule.breach(t)
        self.consecutive_critical = self.consecutive_critical + 1 if rule.critical(t) else 0

        if self.state == TruckState.OK:
            if hit:
                self.episode = _Episode(start=r.ts, rule=rule, hits=[r])
                self.state = TruckState.PENDING
                self._maybe_open(r)
        elif self.state == TruckState.PENDING:
            if hit:
                self.episode.hits.append(r)
                self._maybe_open(r)
            else:
                self._suppress(r.ts, f"back to {fmt_c(t)} at {fmt_time(r.ts)}, "
                                     f"before {fmt_min(self.p.min_duration_min)}")
        elif self.state == TruckState.ALERTING:
            if hit:
                self.episode.hits.append(r)
                self._update_alert(r)
            elif rule.cleared(t):
                self.state = TruckState.RECOVERING
                self.recovery_start = r.ts
                self._event(r.ts, "RECOVERY_STARTED", f"{fmt_c(t)} is {rule.clear_word} {fmt_c(rule.clear_c)}")
        elif self.state == TruckState.RECOVERING:
            if rule.cleared(t):
                if r.ts - self.recovery_start >= self.p.clear_duration:
                    self._resolve(r.ts)
            else:
                self._event(r.ts, "RECOVERY_RESET",
                            f"{fmt_c(t)} is not {rule.clear_word} {fmt_c(rule.clear_c)}; same alert stays open")
                self.recovery_start = None
                self.state = TruckState.ALERTING
                if hit:
                    self.episode.hits.append(r)
                    self._update_alert(r)

    # ---- alert lifecycle
    def _severity(self) -> tuple[Severity, str]:
        ep, rule = self.episode, self.rule
        if rule.critical(ep.peak):
            return Severity.CRITICAL, f"peak {fmt_c(ep.peak)} is {rule.word} {fmt_c(rule.critical_c)}"
        if ep.duration > self.p.critical_duration:
            return Severity.CRITICAL, f"episode is longer than {fmt_min(self.p.critical_duration_min)}"
        return Severity.WARNING, ""

    def _maybe_open(self, r: Reading) -> None:
        ep, rule = self.episode, self.rule
        fast = self.consecutive_critical >= self.p.critical_consecutive
        if ep.duration >= self.p.min_duration:
            trigger = f"{rule.word} {fmt_c(rule.limit_c)} for {fmt_min(minutes(ep.duration))} by timestamps"
        elif fast:
            trigger = (f"{self.consecutive_critical} consecutive readings {rule.word} "
                       f"{fmt_c(rule.critical_c)} (critical fast path)")
        else:
            return
        severity, why = self._severity()
        op = ">" if rule.sign > 0 else "<"
        self.alert = Alert(
            alert_id=alert_id(self.truck_id, rule.kind, ep.start),
            truck_id=self.truck_id,
            type=rule.kind,
            severity=severity,
            status=AlertStatus.OPEN,
            started_at=ep.start,
            fired_at=r.ts,
            last_violation_at=r.ts,
            rule=(f"{op} {fmt_c(rule.limit_c)} for ≥ {fmt_min(self.p.min_duration_min)}, "
                  f"or {self.p.critical_consecutive} consecutive readings {op} {fmt_c(rule.critical_c)}"),
        )
        self._event(r.ts, "OPENED", trigger + (f"; {severity.value}: {why}" if why else ""))
        self.alerts.append(self.alert)
        self.state = TruckState.ALERTING
        self._sync_alert()

    def _update_alert(self, r: Reading) -> None:
        self._sync_alert()
        severity, why = self._severity()
        if self.alert.severity == Severity.WARNING and severity == Severity.CRITICAL:
            self.alert.severity = Severity.CRITICAL
            self._event(r.ts, "ESCALATED", why)

    def _sync_alert(self) -> None:
        a, ep = self.alert, self.episode
        a.last_violation_at = ep.last_hit
        a.peak_c = ep.peak
        a.duration_min = minutes(ep.duration)
        a.reading_count = len(ep.hits)
        a.bridged_gaps = list(ep.bridged)
        a.evidence = list(ep.hits)

    def _resolve(self, ts: datetime) -> None:
        self._sync_alert()
        self.alert.status = AlertStatus.RESOLVED
        self.alert.resolved_at = ts
        self._event(ts, "RESOLVED", f"{self.rule.clear_word} {fmt_c(self.rule.clear_c)} for "
                                    f"{fmt_min(minutes(ts - self.recovery_start))}")
        self.alert = None
        self.episode = None
        self.recovery_start = None
        self.state = TruckState.OK

    def _suppress(self, ended: datetime, why: str) -> None:
        ep, rule = self.episode, self.rule
        self.suppressed.append(SuppressedEpisode(
            truck_id=self.truck_id,
            started_at=ep.start,
            ended_at=ended,
            peak_c=ep.peak,
            duration_min=minutes(ep.duration),
            reading_count=len(ep.hits),
            reason=(f"{len(ep.hits)} reading(s) {rule.word} {fmt_c(rule.limit_c)} from {fmt_time(ep.start)}, "
                    f"{'peak' if rule.sign > 0 else 'lowest'} {fmt_c(ep.peak)}, "
                    f"{fmt_min(minutes(ep.duration))} long; {why}. No alert."),
        ))
        self.episode = None
        self.state = TruckState.OK

    def _event(self, ts: datetime, event: str, detail: str) -> None:
        if self.alert is not None:
            self.alert.events.append({"at": ts.isoformat(), "event": event, "detail": detail})


# --------------------------------------------------------------------------- truck

_STATE_RANK = {TruckState.OK: 0, TruckState.PENDING: 1, TruckState.RECOVERING: 2, TruckState.ALERTING: 3}


class _TruckMachine:
    def __init__(self, truck_id: str, profile: Profile):
        self.truck_id = truck_id
        self.p = profile
        self.trackers = [_Tracker(truck_id, profile, rule) for rule in rules_for(profile)]
        self.prev: Reading | None = None
        self.silence_alerts: list[Alert] = []

    def step(self, r: Reading) -> None:
        if self.prev is not None:
            if r.ts - self.prev.ts > self.p.silence:            # A4
                self.silence_alerts.append(self._silence_alert(self.prev.ts, resolved_at=r.ts))
            for tr in self.trackers:
                tr.on_gap(self.prev, r)
        for tr in self.trackers:
            tr.step(r)
        self.prev = r

    def _silence_alert(self, last_seen: datetime, resolved_at: datetime | None,
                       as_of: datetime | None = None) -> Alert:
        end = resolved_at or as_of
        alert = Alert(
            alert_id=alert_id(self.truck_id, AlertType.SENSOR_SILENT, last_seen),
            truck_id=self.truck_id,
            type=AlertType.SENSOR_SILENT,
            severity=Severity.WARNING,
            status=AlertStatus.RESOLVED if resolved_at else AlertStatus.OPEN,
            started_at=last_seen,
            fired_at=last_seen + self.p.silence,
            last_violation_at=end,
            resolved_at=resolved_at,
            duration_min=minutes(end - last_seen),
            rule=f"no reading for > {fmt_min(self.p.silence_min)}",
        )
        alert.events.append({"at": alert.fired_at.isoformat(), "event": "OPENED",
                             "detail": f"no reading since {fmt_time(last_seen)}"})
        if resolved_at:
            alert.events.append({"at": resolved_at.isoformat(), "event": "RESOLVED", "detail": "data resumed"})
        return alert

    def finish(self, as_of: datetime | None) -> TruckResult:
        silent = False
        if self.prev is not None and as_of is not None:
            gap = as_of - self.prev.ts
            if gap > self.p.silence:
                self.silence_alerts.append(self._silence_alert(self.prev.ts, resolved_at=None, as_of=as_of))
                silent = True
            if gap > self.p.max_gap:
                for tr in self.trackers:
                    if tr.state == TruckState.PENDING:
                        tr._suppress(self.prev.ts, f"no data for {fmt_min(minutes(gap))} after it")

        for tr in self.trackers:
            for a in tr.alerts:
                live = tr.state if a is tr.alert else None
                a.reason = explain(a, self.p, tr.rule, live, tr.recovery_start)
        for a in self.silence_alerts:
            a.reason = explain(a, self.p, None, None, None)

        alerts = sorted([a for tr in self.trackers for a in tr.alerts] + self.silence_alerts,
                        key=lambda a: (a.fired_at, a.type.value))
        suppressed = sorted([s for tr in self.trackers for s in tr.suppressed], key=lambda s: s.started_at)
        lead = max(self.trackers, key=lambda tr: _STATE_RANK[tr.state])   # warm tracker wins ties
        return TruckResult(
            truck_id=self.truck_id,
            profile_name=self.p.name,
            state=TruckState.SENSOR_SILENT if silent else lead.state,
            last_seen=self.prev.ts if self.prev else None,
            reading_count=0,
            alerts=alerts,
            suppressed=suppressed,
            episode_start=lead.episode.start if lead.episode else None,
            last_violation_ts=lead.episode.last_hit if lead.episode else None,
            recovery_start=lead.recovery_start,
            peak_c=lead.episode.peak if lead.episode else None,
            open_alert_id=lead.alert.alert_id if lead.alert else None,
        )


# --------------------------------------------------------------------------- explanations


def explain(a: Alert, p: Profile, rule: Rule | None, live_state: TruckState | None,
            recovery_start: datetime | None) -> str:
    """The 'why' line for an alert: what happened, the evidence and the rule."""
    if a.type == AlertType.SENSOR_SILENT:
        status = (f"Data resumed at {fmt_time(a.resolved_at)}." if a.resolved_at
                  else f"Still silent at {fmt_time(a.last_violation_at)}.")
        return (f"{a.truck_id} sent no reading for {fmt_min(a.duration_min)} after {fmt_time(a.started_at)} UTC. "
                f"{a.severity.value}. Rule: {a.rule}. {status} Silence never closes a temperature alert.")
    gaps = ""
    if a.bridged_gaps:
        n = len(a.bridged_gaps)
        gaps = (f", {n} missing reading{'s' if n > 1 else ''} bridged at "
                + ", ".join(fmt_time(g) for g in a.bridged_gaps))
    extreme = "peak" if rule.sign > 0 else "lowest"
    text = (f"{a.truck_id} {rule.word} {fmt_c(rule.limit_c)} for {fmt_min(a.duration_min)} "
            f"({fmt_time(a.started_at)} to {fmt_time(a.last_violation_at)} UTC), {extreme} {fmt_c(a.peak_c)}, "
            f"{a.reading_count} readings{gaps}. {a.severity.value}. Rule: {a.rule}. "
            f"Fired at {fmt_time(a.fired_at)}.")
    if a.status == AlertStatus.RESOLVED:
        text += (f" Resolved at {fmt_time(a.resolved_at)} after {fmt_min(p.clear_duration_min)} "
                 f"{rule.clear_word} {fmt_c(rule.clear_c)}.")
    elif live_state == TruckState.RECOVERING and recovery_start is not None:
        text += (f" Recovering since {fmt_time(recovery_start)}; it resolves after "
                 f"{fmt_min(p.clear_duration_min)} {rule.clear_word} {fmt_c(rule.clear_c)}, so it stays open.")
    else:
        text += " Still open."
    return text


def verdict(result: TruckResult, p: Profile) -> str:
    temp = [a for a in result.alerts if a.type != AlertType.SENSOR_SILENT]
    silent = [a for a in result.alerts if a.type == AlertType.SENSOR_SILENT]
    parts = []
    if temp:
        open_n = sum(a.status == AlertStatus.OPEN for a in temp)
        kinds = sorted({"too warm" if a.type == AlertType.TEMP_EXCURSION else "too cold" for a in temp})
        parts.append(f"ALERT: {len(temp)} temperature alert{'s' if len(temp) > 1 else ''} "
                     f"({', '.join(kinds)}; {open_n} open)")
    if silent:
        parts.append(f"{len(silent)} sensor-silence alert{'s' if len(silent) > 1 else ''}")
    if result.suppressed:
        n = len(result.suppressed)
        parts.append(f"{n} short excursion{'s' if n > 1 else ''} suppressed as blip{'s' if n > 1 else ''}")
    if result.state == TruckState.PENDING:
        parts.append(f"out of range since {fmt_time(result.episode_start)}, not yet {fmt_min(p.min_duration_min)}")
    if not parts:
        rng = (f"{fmt_c(p.min_temp_c)} to {fmt_c(p.max_temp_c)}" if p.min_temp_c is not None
               else f"at or below {fmt_c(p.max_temp_c)}")
        parts.append(f"no alert; always within {rng}")
    elif not temp and not silent:
        parts.insert(0, "no alert")
    return "; ".join(parts) + f". State {result.state.value}."


# --------------------------------------------------------------------------- entry points


def evaluate_truck(truck_id: str, readings: Iterable[Reading], profile: Profile,
                   as_of: datetime | None = None) -> TruckResult:
    """Replay one truck's readings through the state machine. Input order does not matter."""
    ordered = sorted(readings, key=lambda r: r.ts)
    machine = _TruckMachine(truck_id, profile)
    for r in ordered:
        machine.step(r)
    result = machine.finish(as_of)
    result.reading_count = len(ordered)
    result.verdict = verdict(result, profile)
    return result


def evaluate_all(by_truck: dict[str, list[Reading]], config: Config,
                 as_of: datetime | None = None) -> list[TruckResult]:
    """Evaluate every truck independently. No state is shared across trucks."""
    return [evaluate_truck(t, rs, config.profile_for(t), as_of) for t, rs in sorted(by_truck.items())]
