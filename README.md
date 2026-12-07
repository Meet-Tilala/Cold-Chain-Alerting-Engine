# Cold-Chain Alerting Engine

Alerts Nimbus Freight's ops team **only when a reefer truck is genuinely too warm (or too cold) for a sustained period**, raises **one alert per episode** instead of one per reading, keeps it open until the truck has really recovered, and says **why** every alert fired. Same answer whether readings arrive late, shuffled, duplicated or with gaps.

## Result on the provided dataset

```
$ python -m coldchain run data/sensor_readings.json --no-evidence
TRUCK   STATE          ALERTS  VERDICT
T-01    RECOVERING     1       ALERT: 1 temperature alert (too warm; 1 open)
T-02    OK             0       no alert; 1 short excursion suppressed as blip
T-03    OK             0       no alert; always within 2.0 °C to 8.0 °C
T-04    RECOVERING     1       ALERT: 1 temperature alert (too warm; 1 open); 1 short excursion suppressed
T-05    RECOVERING     1       ALERT: 1 temperature alert (too warm; 1 open)
```

| Truck | What the data contains | Our answer | Starter `alert_utils.py` |
|---|---|---|---|
| T-01 | Real excursion 08:10 to 08:40, peak 9.6 °C | 1 WARNING, fires 08:25, still open (recovering) | Alerts |
| T-02 | One 8.9 °C blip | No alert (blip suppressed) | No alert |
| T-03 | 5.8 to 7.0 °C | No alert | No alert |
| T-04 | 08:25 to 08:45 with the **08:35 reading missing** | 1 WARNING, **20 min**, gap bridged, fires 08:40 | **Misses it** (counts readings: 15 min) |
| T-05 | T-01's readings **shuffled** | Identical to T-01 | **Misses it** (no sort) |

Full report with the reason, evidence readings and event history per alert: [`tests/golden/seed_report.txt`](tests/golden/seed_report.txt).

## How to run

Python 3.10+.

```bash
pip install -r requirements-dev.txt
python -m coldchain run data/sensor_readings.json                    # table: what alerts and why
python -m coldchain run data/sensor_readings.json --format json      # machine-readable
python -m coldchain run data/edge_cases.json --no-evidence           # freezing, critical, silence, dirty data
pytest                                                                # 66 tests
```

Options: `--profile config/profiles.yaml` (cargo thresholds), `--as-of data|now|<ISO time>` (the clock used for sensor-silence checks; default `data` = latest reading in the file), `-v` (log rejected rows and conflicts).

## Rules (all values in `config/profiles.yaml`, per cargo profile)

| Rule | Default (pharma) |
|---|---|
| Too warm | > 8.0 °C (8.0 is fine) |
| Too cold (freezing) | < 2.0 °C; below 0.0 °C is CRITICAL |
| Too long | ≥ 15 min **by timestamps**, never by counting readings |
| Gaps | ≤ 10 min bridged inside an episode; > 10 min ends a pending episode |
| Silence | No reading for > 10 min opens `SENSOR_SILENT`; silence never closes a temperature alert |
| Re-alerting | One alert per episode; at most one open alert per truck and type |
| Clearing (hysteresis) | ≤ 7.5 °C (cold: ≥ 2.5 °C) for ≥ 10 min |
| Severity | CRITICAL if any reading > 10.0 °C (< 0.0 °C) or episode > 60 min; 2 consecutive readings past the critical level alert at once |
| Bad data | Out-of-range temperature (−40 to 60 °C) / humidity, bad timestamp, bad truck id: rejected with a reason. Exact duplicate dropped; conflicting duplicate keeps the higher temperature |
| Unknown truck | Strictest profile (pharma) |

## Key assumptions

1. Timestamps without a zone are UTC.
2. All seed trucks carry pharma cargo (2 to 8 °C); grocery is an example profile.
3. Door openings last under 10 min, so 15 min filters them out.
4. A gap during recovery restarts the 10-min clear timer, because we cannot prove the truck stayed cold.

## Top trade-offs

| We chose | Instead of | Because | We give up |
|---|---|---|---|
| Rules + per-truck state machine | ML anomaly detection | Explainable and auditable for pharma; 54 unlabelled readings cannot train a model | Learning per-route patterns |
| Wait 15 min before alerting | Alert on the first hot reading | Removes blip noise, the root cause of alert fatigue | Up to 15 min latency (the critical fast path covers extremes) |
| Bridge gaps ≤ 10 min | Strictly consecutive readings | One dropped reading must not hide an excursion (T-04) | May merge two short excursions around one missing reading |
| Hysteresis: clear at 7.5 °C for 10 min | Clear on the first reading ≤ 8.0 °C | No open / close / reopen flapping | Alerts stay open up to 10 min longer |

## Requirement to file map

| Requirement | Where | Verified by |
|---|---|---|
| R1 sustained issue only, per truck | `coldchain/engine.py` | `tests/test_dataset.py`, 15-min boundary in `tests/test_rules.py` |
| R2 no alert on blips | `coldchain/engine.py` (PENDING state) | T-02 test |
| R3 no re-alerting | `coldchain/engine.py` (one alert per episode, hysteresis, deterministic ids) | flapping and replay tests |
| R4 configurable "too warm / too long" | `config/profiles.yaml`, `coldchain/config.py` | `tests/test_config.py` |
| R5 gaps | `coldchain/engine.py` (bridging, `SENSOR_SILENT`) | T-04 test, 10 vs 11 min, silence tests |
| R6 out of order / duplicates | `coldchain/ingest.py`, engine sorts its input | T-05 test, Hypothesis shuffle tests, `tests/test_ingest.py` |
| R7 end-to-end "what and why" | `coldchain/cli.py` | golden output `tests/test_cli.py` |
| Starter defects | `starter/alert_utils.py` (unchanged) | `tests/test_starter_defects.py` |

## Layout

```
coldchain/  models.py  config.py  ingest.py  engine.py  cli.py  __main__.py
config/profiles.yaml        data/sensor_readings.json  data/edge_cases.json
tests/                      starter/alert_utils.py (original, kept for comparison)
```

## Known limitations

- Batch CLI only in v1; the REST service, storage and Docker image come in v2.
- Silence at the end of a file is judged against `--as-of` (default: latest reading in the file).
- Humidity is validated and stored but not alerted on (no limit was given).
- Replay re-evaluates a truck's full history; a production store would bound it (for example 24 h).
