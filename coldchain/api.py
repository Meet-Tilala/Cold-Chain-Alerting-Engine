"""REST API (v2): POST /readings, GET /alerts, GET /trucks/{id}, GET /health, GET /ready.

Run:  INGEST_API_KEY=... READ_API_KEY=... uvicorn coldchain.api:app --port 8000
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import random
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from . import __version__
from .config import load_config
from .ingest import load_records
from .logs import setup_json_logging
from .service import ColdChainService
from .store import Store

log = logging.getLogger("coldchain.api")

MAX_BATCH = 1000
ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = Path(__file__).resolve().parent / "static" / "dashboard.html"
DASHBOARD_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": ("default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' "
                                "'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"),
}
DEMO_DATASETS = {"seed": "sensor_readings.json", "edge_cases": "edge_cases.json"}


def _keys(name: str) -> tuple[str, ...]:
    """Comma-separated, so a key can be rotated by running old and new side by side."""
    return tuple(k.strip() for k in os.environ.get(name, "").split(",") if k.strip())


@dataclass
class Settings:
    ingest_keys: tuple[str, ...] = field(default_factory=lambda: _keys("INGEST_API_KEY"))
    read_keys: tuple[str, ...] = field(default_factory=lambda: _keys("READ_API_KEY"))
    db_path: str = field(default_factory=lambda: os.environ.get("DB_PATH", "coldchain.db"))
    profile_path: str | None = field(default_factory=lambda: os.environ.get("PROFILE_PATH") or None)
    watch_silence: bool = field(
        default_factory=lambda: os.environ.get("WATCH_SILENCE", "true").lower() in ("1", "true", "yes"))
    watchdog_interval_s: float = field(default_factory=lambda: float(os.environ.get("WATCHDOG_INTERVAL_S", "60")))
    log_level: str = field(default_factory=lambda: os.environ.get("LOG_LEVEL", "INFO"))
    # Demo mode adds "load sample data" and "reset" buttons to the dashboard. Off by default.
    demo_mode: bool = field(
        default_factory=lambda: os.environ.get("DEMO_MODE", "false").lower() in ("1", "true", "yes"))
    data_dir: str = field(default_factory=lambda: os.environ.get("DATA_DIR", str(ROOT / "data")))


# ------------------------------------------------------------------ request / response models

class ReadingsIn(BaseModel):
    readings: list[Any] = Field(..., min_length=1, max_length=MAX_BATCH,
                                description="Rows like {truck_id, timestamp, temperature_c, humidity_pct}")


class DemoLoadIn(BaseModel):
    dataset: Literal["seed", "edge_cases"] = "seed"
    shuffle: bool = False


class IngestOut(BaseModel):
    accepted: int
    duplicates: int
    conflicts: list[dict]
    rejected: list[dict]
    trucks_evaluated: list[str]
    alert_events: list[dict]


# ------------------------------------------------------------------ auth

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require(scope: Literal["ingest", "read"]):
    def check(request: Request, key: str | None = Depends(api_key_header)) -> None:
        s: Settings = request.app.state.settings
        allowed = s.ingest_keys if scope == "ingest" else s.read_keys
        if not allowed:
            raise HTTPException(503, f"{scope} API key is not configured on the server")
        if not key:
            raise HTTPException(401, "missing X-API-Key header", headers={"WWW-Authenticate": "ApiKey"})
        if any(hmac.compare_digest(key.encode(), k.encode()) for k in allowed):
            return
        if any(hmac.compare_digest(key.encode(), k.encode()) for k in s.ingest_keys + s.read_keys):
            raise HTTPException(403, f"this key does not have the {scope} scope")
        raise HTTPException(401, "invalid API key", headers={"WWW-Authenticate": "ApiKey"})
    return check


# ------------------------------------------------------------------ app

async def _watchdog(app: FastAPI) -> None:
    """Silence can only be seen by a clock, not by incoming data, so re-check every interval."""
    s: Settings = app.state.settings
    while True:
        await asyncio.sleep(s.watchdog_interval_s)
        try:
            await asyncio.to_thread(app.state.service.rebuild_all)
        except Exception:   # keep the watchdog alive; the next tick retries
            log.exception("silence watchdog failed", extra={"event": "WATCHDOG_ERROR"})


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_json_logging(settings.log_level)
        store = Store(settings.db_path)
        app.state.store = store
        app.state.service = ColdChainService(store, load_config(settings.profile_path), settings.watch_silence)
        n = app.state.service.rebuild_all()   # state is a cache: rebuild it from stored readings
        if not settings.ingest_keys or not settings.read_keys:
            log.warning("API keys missing: protected endpoints will return 503", extra={"event": "AUTH_NOT_CONFIGURED"})
        log.info("service started", extra={"event": "STARTED", "trucks_rebuilt": n, "version": __version__})
        task = asyncio.create_task(_watchdog(app)) if settings.watch_silence else None
        yield
        if task:
            task.cancel()
        store.close()

    app = FastAPI(title="Cold-Chain Alerting Engine", version=__version__, lifespan=lifespan,
                  description="Alerts only on sustained temperature excursions, one alert per episode, with reasons.")
    app.state.settings = settings

    @app.exception_handler(sqlite3.Error)
    async def db_error(_: Request, exc: sqlite3.Error):
        log.error("database error", extra={"event": "DB_ERROR", "reason": str(exc)})
        return JSONResponse({"detail": "database unavailable, retry later"}, status_code=503)

    @app.post("/readings", response_model=IngestOut, dependencies=[Depends(require("ingest"))],
              summary="Ingest a batch of up to 1,000 readings (idempotent; safe to retry)")
    def post_readings(body: ReadingsIn, request: Request):
        out = request.app.state.service.ingest(body.readings)
        if out["rejected"] and not (out["accepted"] or out["duplicates"] or out["conflicts"]):
            return JSONResponse(out, status_code=422)
        return out

    @app.get("/alerts", dependencies=[Depends(require("read"))], summary="List alerts with reason and summary")
    def get_alerts(request: Request,
                   status: Literal["OPEN", "RESOLVED"] | None = None,
                   truck_id: str | None = Query(None, pattern=r"^[A-Za-z0-9-]{1,32}$"),
                   type: Literal["TEMP_EXCURSION", "TEMP_LOW", "SENSOR_SILENT"] | None = None,
                   evidence: bool = False,
                   limit: int = Query(200, ge=1, le=1000)):
        alerts = request.app.state.store.list_alerts(status, truck_id, type, limit)
        if not evidence:
            for a in alerts:
                a.pop("evidence", None)
        return {"count": len(alerts), "alerts": alerts}

    @app.get("/trucks", dependencies=[Depends(require("read"))], summary="Every truck's current state")
    def get_trucks(request: Request):
        return {"trucks": request.app.state.store.trucks()}

    @app.get("/trucks/{truck_id}", dependencies=[Depends(require("read"))],
             summary="One truck's state, latest reading and open alerts")
    def get_truck(request: Request, truck_id: str):
        store = request.app.state.store
        truck = store.truck(truck_id)
        if truck is None:
            raise HTTPException(404, f"no readings for truck {truck_id}")
        truck["open_alerts"] = store.list_alerts("OPEN", truck_id)
        for a in truck["open_alerts"]:
            a.pop("evidence", None)
        return truck

    @app.get("/trucks/{truck_id}/readings", dependencies=[Depends(require("read"))],
             summary="A truck's readings with its profile limits and suppressed blips (for charts)")
    def get_truck_readings(request: Request, truck_id: str, limit: int = Query(2000, ge=1, le=10000)):
        store = request.app.state.store
        truck = store.truck(truck_id)
        if truck is None:
            raise HTTPException(404, f"no readings for truck {truck_id}")
        readings = store.readings_for(truck_id)[-limit:]
        profile = asdict(request.app.state.service.config.profile_for(truck_id))
        return {
            "truck_id": truck_id,
            "state": truck["state"],
            "profile": profile,
            "readings": [{"ts": r.ts.isoformat(), "temperature_c": r.temperature_c, "humidity_pct": r.humidity_pct}
                         for r in readings],
            "suppressed": truck["suppressed"],
        }

    # ------------------------------------------------------------------ dashboard and demo

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/dashboard")

    @app.get("/dashboard", include_in_schema=False)
    def dashboard():
        # Static page; it holds no data and calls the API with the key the user enters.
        return FileResponse(DASHBOARD, media_type="text/html", headers=DASHBOARD_HEADERS)

    @app.get("/meta", summary="Service mode for the dashboard (no data exposed)")
    def meta(request: Request):
        s: Settings = request.app.state.settings
        return {"version": __version__, "demo_mode": s.demo_mode, "watch_silence": s.watch_silence,
                "datasets": list(DEMO_DATASETS) if s.demo_mode else []}

    def _demo_only(request: Request) -> None:
        if not request.app.state.settings.demo_mode:
            raise HTTPException(404, "demo mode is off (set DEMO_MODE=true)")

    @app.post("/demo/load", dependencies=[Depends(require("ingest")), Depends(_demo_only)],
              summary="Demo mode: ingest a bundled dataset, optionally shuffled")
    def demo_load(body: DemoLoadIn, request: Request):
        rows = load_records(Path(request.app.state.settings.data_dir) / DEMO_DATASETS[body.dataset])
        if body.shuffle:
            random.shuffle(rows)
        totals = {"accepted": 0, "duplicates": 0, "conflicts": 0, "rejected": 0, "alert_events": 0}
        for i in range(0, len(rows), MAX_BATCH):
            out = request.app.state.service.ingest(rows[i:i + MAX_BATCH])
            for k in totals:
                totals[k] += out[k] if isinstance(out[k], int) else len(out[k])
        log.info("demo dataset loaded", extra={"event": "DEMO_LOAD", "dataset": body.dataset, **totals})
        return {"dataset": body.dataset, "shuffled": body.shuffle, **totals}

    @app.post("/demo/reset", dependencies=[Depends(require("ingest")), Depends(_demo_only)],
              summary="Demo mode: delete all readings and alerts")
    def demo_reset(request: Request):
        request.app.state.store.reset()
        log.info("demo data reset", extra={"event": "DEMO_RESET"})
        return {"status": "reset"}

    @app.get("/health", summary="Liveness and counters (no data exposed)")
    def health(request: Request):
        return {"status": "ok", "version": __version__, "metrics": request.app.state.service.stats}

    @app.get("/ready", summary="Readiness: the database answers")
    def ready(request: Request):
        try:
            request.app.state.store.ping()
        except sqlite3.Error:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready", **request.app.state.store.counts()}

    return app


app = create_app()
