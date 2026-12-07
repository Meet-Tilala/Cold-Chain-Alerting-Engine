# Cold-Chain Alerting Engine

Alerts Nimbus Freight's ops team **only when a reefer truck is genuinely too warm (or too cold) for a sustained period**. It raises **one alert per episode** instead of one per reading, keeps it open until the truck has really recovered, and says **why** every alert fired. The answer is the same whether readings arrive late, shuffled, duplicated or with gaps.

- **v1.0** (git tag): core engine + CLI report + tests.
- **v2.0** (git tag): REST API, SQLite store, scoped API keys, JSON logs, plain-English summaries, Docker, CI, deploy configs.
- **v2.1** (git tag): web dashboard for ops (fleet view, temperature charts with alert episodes, alert feed, demo data loader).

Design document: [`SOLUTION_DESIGN.md`](SOLUTION_DESIGN.md) (LaTeX source and PlantUML diagrams in [`docs/design/`](docs/design/)).

## Result on the provided dataset

| Truck | What the data contains | Our answer | Starter `alert_utils.py` |
|---|---|---|---|
| T-01 | Real excursion 08:10 to 08:40, peak 9.6 °C | **1 WARNING**, fires 08:25, still open (recovering) | Alerts |
| T-02 | One 8.9 °C blip | No alert (blip suppressed) | No alert |
| T-03 | 5.8 to 7.0 °C | No alert | No alert |
| T-04 | 08:25 to 08:45 with the **08:35 reading missing** | **1 WARNING**, **20 min**, gap bridged, fires 08:40 | **Misses it** (counts readings: 15 min) |
| T-05 | T-01's readings **shuffled** | Identical to T-01 | **Misses it** (no sort) |

Example alert, exactly as printed:

> **Why:** T-04 above 8.0 °C for 20 min (08:25 to 08:45 UTC), peak 9.1 °C, 4 readings, 1 missing reading bridged at 08:35. WARNING. Rule: > 8.0 °C for ≥ 15 min, or 2 consecutive readings > 10.0 °C. Fired at 08:40. Recovering since 08:50; it resolves after 10 min at or below 7.5 °C, so it stays open.
> **Summary:** Truck T-04 was above the safe limit of 8.0 °C for 20 min from 08:25, peaking at 9.1 °C; it is now recovering, and the alert stays open until it holds a safe temperature for 10 min.

Full report with evidence readings and event history: [`tests/golden/seed_report.txt`](tests/golden/seed_report.txt).

## Dashboard

![Dashboard: fleet cards, T-04 temperature chart with the ignored blip, the bridged 08:35 reading and the open WARNING episode](docs/dashboard.png)

`/dashboard` is one static page served by the API (no build step, no framework). It shows each truck's state, a temperature chart with the safe band, limits, alert episodes, ignored blips, silent periods and bridged missing readings, and every alert with its reason, summary and history. It is a client of the same REST API and holds no data itself: the user enters the read key (and the ingest key to upload a file). With `DEMO_MODE=true` it can also load the case-study or edge-case data, shuffled if you like, and reset.

## How to run

Python 3.10+.

```bash
pip install -r requirements-dev.txt
pytest                                                              # 96 tests, < 3 s

# 1. CLI: "what would I alert on, and why"
python -m coldchain run data/sensor_readings.json                  # table with reasons and evidence
python -m coldchain run data/sensor_readings.json --format json    # machine-readable
python -m coldchain run data/edge_cases.json --no-evidence         # freezing, critical, silence, dirty data

# 2. REST API + dashboard
export INGEST_API_KEY=dev-ingest READ_API_KEY=dev-read WATCH_SILENCE=false DEMO_MODE=true
uvicorn coldchain.api:app --port 8000
# open http://localhost:8000/dashboard (keys: dev-read / dev-ingest) · API docs at /docs
python scripts/post_readings.py data/sensor_readings.json --key dev-ingest --shuffle
curl -H "X-API-Key: dev-read" "localhost:8000/alerts?status=OPEN"

# 3. Docker
docker build -t coldchain .
docker run -p 8000:8000 -e INGEST_API_KEY=dev-ingest -e READ_API_KEY=dev-read -e WATCH_SILENCE=false -e DEMO_MODE=true coldchain
```

CLI options: `--profile` (cargo thresholds YAML), `--as-of data|now|<ISO>` (clock for silence checks; default = latest reading in the file), `-v` (log rejected rows and conflicts).
`WATCH_SILENCE=false` is for replaying old files; in live mode (default) a truck with no data for 10 min is flagged `SENSOR_SILENT`.

## Rules (per cargo profile in `config/profiles.yaml`; defaults for pharma)

| Rule | Default |
|---|---|
| Too warm | > 8.0 °C (8.0 is fine) |
| Too cold (freezing) | < 2.0 °C (2.0 is fine); below 0.0 °C is CRITICAL |
| Too long | ≥ 15 min **by timestamps**, never by counting readings |
| Gaps | ≤ 10 min bridged inside an episode; > 10 min ends a pending episode |
| Silence | No reading for > 10 min opens `SENSOR_SILENT`; silence never closes a temperature alert |
| Re-alerting | One alert per episode; at most one open alert per truck and type (unique DB index) |
| Clearing (hysteresis) | ≤ 7.5 °C (cold: ≥ 2.5 °C) for ≥ 10 min |
| Severity | CRITICAL if any reading > 10.0 °C (< 0.0 °C) or episode > 60 min; 2 consecutive readings past the critical level alert at once |
| Bad data | Rejected with a reason: temperature outside −40 to 60 °C, humidity outside 0 to 100 %, bad timestamp or truck id, > 5 min in the future. Exact duplicate dropped; conflicting duplicate keeps the higher temperature |
| Unknown truck | Strictest profile (pharma) |

## Key assumptions

1. Timestamps without a zone are UTC.
2. All seed trucks carry pharma cargo (2 to 8 °C); `grocery_chilled` is an example profile.
3. Door openings last under 10 min, so a 15-min window filters them out.
4. A gap during recovery restarts the 10-min clear timer: we cannot prove the truck stayed in range.

## Top trade-offs

| We chose | Instead of | Because | We give up |
|---|---|---|---|
| Rules + per-truck state machine | ML anomaly detection | Explainable and auditable for pharma; 54 unlabelled readings cannot train a model | Learning per-route patterns |
| 15-min window, gaps ≤ 10 min bridged, clear at 7.5 °C for 10 min | Alert on every reading above the limit | Removes blips (the cause of alert fatigue); one dropped reading cannot hide an excursion (T-04); no open/close flapping | Up to 15 min latency (the critical fast path covers extremes); alerts stay open up to 10 min after recovery |
| Replay a truck from stored readings on every change | Patch state incrementally | Late or shuffled data gives the same answer by construction; crash recovery is free | Replay cost grows with history (bounded lookback is future work) |
| Template summaries | LLM-written text | Same wording every time, works offline, no data leaves the service, cannot affect alert decisions | Less natural wording; an LLM rewrite can be added later with the template as fallback |

## Requirement to file map

| Requirement | Where | Verified by |
|---|---|---|
| R1 sustained issue only, per truck | `coldchain/engine.py` | `tests/test_dataset.py`; 15-min boundary in `tests/test_rules.py` |
| R2 no alert on blips | `coldchain/engine.py` (PENDING state) | T-02 test |
| R3 no re-alerting | `coldchain/engine.py`, `coldchain/store.py` (unique open index) | flapping, replay and re-POST tests |
| R4 configurable "too warm / too long" | `config/profiles.yaml`, `coldchain/config.py` | `tests/test_config.py` |
| R5 gaps and silence | `coldchain/engine.py`, watchdog in `coldchain/api.py` | T-04 test, 10 vs 11 min, silence tests |
| R6 out of order / duplicates | `coldchain/ingest.py`, `coldchain/service.py` (replay) | T-05 test, Hypothesis shuffle tests, late-reading API test |
| R7 end-to-end "what and why" | `coldchain/cli.py` | golden output, `tests/test_cli.py` |
| R10 readable summary (bonus) | `coldchain/summary.py` (template) | `tests/test_summary.py` |
| R11 hosting | `Dockerfile`, `deploy/README.md`, `render.yaml` | container smoke test in CI |
| R12 security, testing, ops | `coldchain/api.py`, `coldchain/logs.py`, `.github/workflows/ci.yml` | `tests/test_api.py` (401/403/422/idempotency/restart) |
| Operator view and demo | `coldchain/static/dashboard.html`, `coldchain/api.py` | `tests/test_dashboard.py` |
| Assumptions, trade-offs, design | `SOLUTION_DESIGN.md`, `docs/design/main.tex` | Review |

## API

| Endpoint | Key scope | Purpose |
|---|---|---|
| `POST /readings` | ingest | Batch of up to 1,000 readings; returns accepted, duplicate, conflict and rejected counts with reasons. Idempotent |
| `GET /alerts?status=&truck_id=&type=&evidence=` | read | Alerts with reason, summary and event history |
| `GET /trucks`, `GET /trucks/{id}` | read | Current state, latest reading, open alerts |
| `GET /trucks/{id}/readings` | read | Readings, profile limits and ignored blips (for charts) |
| `GET /dashboard`, `GET /meta` | none | The dashboard page and service mode; no sensor data |
| `POST /demo/load`, `POST /demo/reset` | ingest | Only when `DEMO_MODE=true`: load bundled data, or delete all data |
| `GET /health`, `GET /ready` | none | Liveness with counters; readiness checks the database |

Keys go in the `X-API-Key` header and are compared in constant time. The ingest key cannot read and the read key cannot ingest.

## Layout

```
SOLUTION_DESIGN.md        design document (generated from docs/design/main.tex)
coldchain/   engine.py (state machine)  ingest.py  config.py  models.py  cli.py
             store.py (SQLite)  service.py  api.py  summary.py  logs.py  static/dashboard.html
config/profiles.yaml      data/sensor_readings.json  data/edge_cases.json
docs/design/              main.tex (LaTeX source), diagrams/*.puml (PlantUML)
tests/ (96)               starter/alert_utils.py (original, kept to prove its defects)
Dockerfile  render.yaml  deploy/README.md  .github/workflows/ci.yml  .env.example  scripts/
```

## Known limitations and next steps

- **Single node.** SQLite allows one writer. 10x the fleet (about 33 readings/s) still fits; beyond that, partition by `truck_id` behind Kafka or Event Hubs and move to Postgres (no state is shared across trucks).
- **Replay reads a truck's whole history.** A production store would bound it (for example 24 h) or snapshot state.
- **Summaries are template-based.** `LLM_API_KEY` in `.env.example` is a placeholder for a future LLM rewrite; alert decisions never depend on it.
- **No notifications yet.** Alerts are pulled via the API; a Slack or Teams notifier and acknowledge/assign workflow are future work.
- **Humidity** is validated and stored but not alerted on (no limit was given).
- **Not yet hosted.** Configs for Azure Container Apps, Cloud Run and Render are in `deploy/`. Free hosts lose SQLite data on redeploy. A production AWS architecture (IoT Core, Kinesis by truck, Lambda, DynamoDB, S3, SNS) is a target design in `SOLUTION_DESIGN.md`, not deployed.
