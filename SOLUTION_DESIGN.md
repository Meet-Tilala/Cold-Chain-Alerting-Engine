# Solution Design: Cold-Chain Alerting Engine

Nimbus Freight: sustained-excursion alerting for refrigerated trucks. HCLTech FDE Case Study Challenge, Case 2.

> Generated from `docs/design/main.tex` by `scripts/build_design_md.py` for reading in the repository.
> The PDF exported from the LaTeX source is the formatted version. Diagrams are PlantUML sources in
> `docs/design/diagrams/`.

## 1. Introduction

### Context

Nimbus Freight operates refrigerated (reefer) trucks that carry pharmaceutical and grocery cargo. Each truck has a sensor that reports temperature and humidity every few minutes. The current alerting raises a notification for every reading above a threshold. The operations team receives so many alerts that it has stopped acting on them, and real excursions are missed among the noise.

### Problem statement

Design and build a service that reads the sensor stream and alerts the operations team only when a specific truck has a *sustained* temperature problem. A brief blip must not alert. An ongoing problem must produce one alert, not a new alert every few minutes. Every alert must state why it fired. The service must give the same answer when readings arrive late, out of order, duplicated or with gaps, which happens routinely because truck connectivity is unreliable.

### Objectives

The design is judged against five measurable objectives:

1.  Every sustained excursion in the seed dataset raises an alert.

2.  A single out-of-range reading, or any run shorter than the sustain window, never raises an alert.

3.  One episode produces exactly one alert, which is updated (and escalated if needed) instead of repeated.

4.  Every alert states the truck, the time window, the peak value, the duration, the rule that fired and the readings used as evidence.

5.  The output is independent of input order: any permutation of the same readings produces identical alerts.

### Scope

The solution is delivered in two tagged versions. **v1.0** is the core engine with a command-line report and the test suite. **v2.0** wraps the same engine in a REST service with persistent storage, scoped API keys, structured logs, a web dashboard for operations staff, a container image, continuous integration and deployment configuration. Section 7 describes a production deployment on AWS as a target design; it is not deployed. Humidity alerting, push notifications and LLM-generated summaries are out of scope and listed as future work in Section 14.

## 2. Analysis of the Provided Material

### Dataset

`sensor_readings.json` contains 54 readings from five trucks (T-01 to T-05) between 08:00 and 08:50 on 20 July 2026, at a nominal interval of 5 minutes. Timestamps carry no time zone. There are no duplicate (truck, timestamp) pairs. One reading is missing: T-04 has no reading at 08:35. The readings of T-05 are stored out of chronological order.

### Starter code review

The supplied `alert_utils.py` groups consecutive readings above 8.0 °C into episodes and alerts on episodes of at least 20 minutes. Replaying it against the dataset exposes five defects:

1.  **Duration is computed from the number of readings**, as (n − 1) × 5 minutes. For T-04 the second episode spans 08:25 to 08:45 (20 minutes) but contains only four readings, so the function reports 15 minutes and the alert is missed.

2.  **Readings are not sorted**, although the function documents that it assumes sorted input. T-05 is split into three fragments of 0, 5 and 15 minutes and is missed. With the window lowered to 15 minutes, T-05 alerts by accident on a four-reading fragment with a start time of 08:30 instead of 08:10.

3.  **Episodes split only when the truck identifier changes**, so input that interleaves trucks would merge readings of different trucks.

4.  **Duplicates are not handled**; a retried delivery would lengthen an episode.

5.  **There is no clear condition**, so nothing prevents an oscillating temperature from opening a new alert on every crossing.

The implementation keeps the starter’s threshold test (strictly greater than 8.0 °C) and its notion of an episode, and replaces the duration, ordering and alert-lifecycle logic. The original file is retained in the repository, and two tests reproduce defects 1 and 2.

### Expected outcome

Table 1 gives the outcome under the rules of Section 5. It is asserted by the dataset tests and by the container smoke test in CI.

| **Truck** | **Data**                                                              | **This design**                                                                                 | **Starter code (20 min)**  |
|:----------|:----------------------------------------------------------------------|:------------------------------------------------------------------------------------------------|:---------------------------|
| T-01      | Above 8.0 °C from 08:10 to 08:40, peak 9.6 °C                         | One WARNING, fired 08:25; recovering at end of data, alert stays open                           | Alerts                     |
| T-02      | One reading of 8.9 °C at 08:10                                        | No alert; episode suppressed as a blip                                                          | No alert                   |
| T-03      | 5.8 to 7.0 °C throughout                                              | No alert (control)                                                                              | No alert                   |
| T-04      | 08:05–08:10 above 8.0 °C; 08:25–08:45 above 8.0 °C with 08:35 missing | First episode suppressed (5 min). One WARNING for 20 min, peak 9.1 °C, gap bridged, fired 08:40 | Misses it (reports 15 min) |
| T-05      | T-01’s readings, shuffled                                             | Identical to T-01                                                                               | Misses it (unsorted)       |

Expected alerts on the seed dataset: three WARNING alerts, all open at 08:50.

The alert for T-04 is reported as follows:

> T-04 above 8.0 °C for 20 min (08:25 to 08:45 UTC), peak 9.1 °C, 4 readings, 1 missing reading bridged at 08:35. WARNING. Rule: > 8.0 °C for ≥ 15 min, or 2 consecutive readings > 10.0 °C. Fired at 08:40. Recovering since 08:50; it resolves after 10 min at or below 7.5 °C, so it stays open.

## 3. Constraints

1.  **Time and team.** The build is limited to roughly four hours by one engineer. The design therefore favours a small number of components with deterministic behaviour that can be fully tested, over distributed infrastructure that cannot be verified in that time.

2.  **Cost.** No paid cloud account is available. The service must run locally and on free or credit-based hosting, which rules out managed streaming and database services for the delivered version. The AWS architecture in Section 7 is a design, not a deployment.

3.  **Data.** 54 unlabelled readings over 50 minutes are enough to exercise rules but not to train or validate a statistical model, and they give no evidence of which excursions the customer considers genuine.

4.  **Operating environment.** Connectivity from trucks is intermittent, so data arrives late, out of order, duplicated or not at all. Pharmaceutical cargo tolerates no missed excursion, while the existing system has already shown that excessive alerting causes alerts to be ignored. Both failure modes have a real cost.

## 4. Assumptions

Each assumption below is to be confirmed with the customer; each is isolated in configuration or in one function so that changing it does not change the design.

1.  **Timestamps without an offset are UTC.** Timestamps with an offset are converted to UTC, so the same instant expressed in two zones is treated as a duplicate.

2.  **All five seed trucks carry pharmaceutical cargo with a 2 to 8 °C label range.** Trucks not listed in the configuration receive the strictest (pharmaceutical) profile, so an unmapped truck can only over-alert, never under-alert.

3.  **Door openings and similar handling events last less than 10 minutes.** A 15-minute sustain window therefore filters them without hiding a genuine reefer failure.

4.  **A data gap during recovery cannot count as time in range.** If no reading arrives for more than 10 minutes while an alert is recovering, the 10-minute clear timer restarts, because the service cannot show the truck stayed in range.

## 5. Alerting Rules

### Definitions

**Out-of-range reading**  
A reading strictly above the upper limit (*too warm*) or strictly below the lower limit (*too cold*). A reading exactly at a limit is in range.

**Episode**  
A run of out-of-range readings in one direction for one truck, ordered by timestamp. Gaps of up to 10 minutes between consecutive readings are bridged and do not end the episode; the timestamps of the missing readings are recorded on the alert.

**Duration**  
The time from the first to the last out-of-range reading of the episode, computed from timestamps. Reading counts are never used.

**Alert**  
One record per episode, of type `TEMP_EXCURSION` (too warm), `TEMP_LOW` (too cold) or `SENSOR_SILENT`, with severity WARNING or CRITICAL and status OPEN or RESOLVED.

### Rules

Warm and cold excursions are evaluated by two independent trackers with the same lifecycle (Figure (state-machine)). The values given are the pharmaceutical defaults.

1.  **Open.** An alert opens when an episode’s duration reaches 15 minutes. It also opens immediately, without waiting for the window, when two consecutive readings are past the critical level (above 10.0 °C, or below 0.0 °C). A single reading past the critical level does not use this fast path, which protects against one faulty sample.

2.  **Suppress.** An episode that returns in range before 15 minutes, or is interrupted by a gap of more than 10 minutes, ends without an alert. It is recorded as a suppressed episode so the report can show what was deliberately ignored.

3.  **Update and escalate.** While the alert is open, further out-of-range readings update its duration, peak, evidence and bridged gaps. Severity is CRITICAL if any reading is past the critical level or the episode exceeds 60 minutes; a WARNING that meets either condition is escalated in place, and an `ESCALATED` event is appended to the alert’s history. No second alert is created.

4.  **Recover and resolve.** A reading at or below 7.5 °C (warm) or at or above 2.5 °C (cold) starts a recovery timer. The alert resolves only after readings have stayed inside that clear band for at least 10 minutes. A reading outside the clear band, or a gap of more than 10 minutes, restarts the timer and the same alert remains open. The 0.5 °C hysteresis band prevents an oscillating temperature from opening and closing alerts repeatedly.

5.  **Silence.** If no reading arrives for more than 10 minutes, a `SENSOR_SILENT` WARNING opens. It resolves when data resumes. Silence never resolves an open temperature alert.

6.  **One open alert.** At most one OPEN alert exists per truck and alert type. This is enforced by the engine and by a partial unique index in the database.

### Data quality rules

A reading is rejected, with the reason returned to the caller and logged, if its truck identifier does not match `[A-Za-z0-9-]{1,32}`, its timestamp is not ISO-8601 or is more than 5 minutes in the future, its temperature is outside −40 to 60 °C, or its humidity is outside 0 to 100%. Rejected readings are never stored. An exact duplicate of a stored (truck, timestamp) pair is dropped, which makes retries safe. A duplicate with different values keeps the higher temperature, because under-reporting heat is the more dangerous error, and a `DATA_CONFLICT` event is logged.

### Cargo profiles

All thresholds are read from `config/profiles.yaml`, validated at start-up (for example, the clear level must lie inside the limits and the critical level outside them), and selected per truck. Two profiles are provided:

| **Parameter**                               |     **pharma**      | **grocery_chilled** (example) |
|:--------------------------------------------|:-------------------:|:-----------------------------:|
| Upper limit / clear / critical              | 8.0 / 7.5 / 10.0 °C |      5.0 / 4.5 / 8.0 °C       |
| Lower limit / clear / critical              | 2.0 / 2.5 / 0.0 °C  |     0.0 / 0.5 / −2.0 °C     |
| Sustain window                              |       15 min        |            20 min             |
| Gap bridged up to / silence after           |     10 / 10 min     |          10 / 15 min          |
| Clear duration                              |       10 min        |            10 min             |
| Escalate after                              |       60 min        |            90 min             |
| Consecutive critical readings for fast path |          2          |               2               |

Cargo profile parameters.

## 6. Solution Architecture

### Overview

The delivered system is a single Python service packaged as one container (Figure (architecture)). Two entry points share the same engine: the command-line interface evaluates a file and prints the report, and the REST API accepts readings continuously and keeps state in SQLite. A web dashboard, served by the same service, is a client of the REST API and adds no logic of its own.

> **Figure (architecture).** Implemented architecture. The sensor gateway posts readings to the API with the ingest key; ops users read alerts with the read key; the CLI evaluates files directly. Ingest validates and deduplicates, the service stores readings in one transaction and replays each affected truck through the engine, the summary module adds a templated sentence, and results are saved to SQLite and logged as JSON. A watchdog re-evaluates trucks every 60 seconds to detect silence. Source: `docs/design/diagrams/architecture.puml`.

### Processing pipeline

Every change is handled by the same four steps.

1.  **Validate.** `ingest.py` parses each record, converts its timestamp to UTC, applies the data quality rules and separates accepted readings from rejections.

2.  **Store.** `service.py` upserts the accepted readings keyed on (truck, timestamp) inside one transaction per batch, so a batch is applied completely or not at all.

3.  **Replay.** For every truck touched by the batch, all of its stored readings are loaded, sorted by timestamp and passed to `engine.py`. The engine is a pure function of (readings, profile, evaluation time) and returns the truck’s state, its alerts and its suppressed episodes.

4.  **Persist and report.** The result replaces the truck’s row in `truck_state` and its alerts in `alerts`. Differences from the previous result are emitted as `ALERT_OPENED`, `ALERT_ESCALATED` or `ALERT_RESOLVED` log events.

### Per-truck state machine

Each tracker moves through four states (Figure (state-machine)). OK means in range. PENDING means an episode is in progress but has not met the opening rule. ALERTING means one alert is open. RECOVERING means the alert is open and the clear timer is running. Silence is tracked alongside the machine rather than as a state of it, so that a silent truck keeps its open temperature alert.

> **Figure (state-machine).** Alert lifecycle for one truck and one direction. A reading out of range moves OK to PENDING. PENDING returns to OK without an alert if the truck is back in range before 15 minutes or a gap exceeds 10 minutes, and moves to ALERTING after 15 minutes by timestamps or two consecutive critical readings. ALERTING updates and escalates the same alert and moves to RECOVERING inside the clear band. RECOVERING returns to ALERTING on a reading outside the band or a gap over 10 minutes, and resolves to OK after 10 minutes inside the band. Source: `docs/design/diagrams/state-machine.puml`.

### Determinism and late data

Because the engine sorts its input and holds no state between calls, a late or out-of-order reading requires no separate code path: it is stored, and its truck is replayed. Alert identifiers are derived from the truck, the alert type and the episode start time (for example `T-04:TEMP_EXCURSION:20260720T082500Z`), so replaying unchanged data reproduces the same identifiers and never creates a second alert. If a late reading moves an episode’s start earlier, the replay produces the corrected alert and the stored alert is replaced by it. Restarting the service loses no state, because state is recomputed from stored readings.

### Data model

`readings` holds every accepted reading with primary key (`truck_id`, `ts`). `truck_state` holds one row per truck: state, episode start, last out-of-range timestamp, recovery start, last reading time, peak value and open alert identifier; it is a cache that replay can rebuild at any time. `alerts` holds each alert with its type, severity, status, start, fire, last-violation and resolve times, peak, duration, reading count, bridged gaps, evidence readings, reason, summary and event history. A partial unique index on (`truck_id`, `type`) where status is OPEN enforces rule 6. SQLite runs in write-ahead-log mode.

### Interfaces

**CLI**  
`python -m coldchain run <file>` prints, for every truck, a verdict, each alert with its reason and evidence, and each suppressed episode. Options select JSON output, a profile file, and the evaluation time used for silence (`–as-of`).

**POST /readings**  
(ingest key) accepts 1 to 1,000 readings and returns the counts of accepted, duplicate, conflicting and rejected readings, with a reason per rejected row. A partially valid batch is accepted; a batch with no valid row returns 422.

**GET /alerts**  
(read key) lists alerts filtered by status, truck and type, each with reason, summary, event history and optionally evidence.

**GET /trucks, GET /trucks/{id}**  
(read key) return current state, latest reading and open alerts.

**GET /health, GET /ready**  
(no key) report liveness with counters, and readiness by querying the database. Neither returns sensor data.

**Dashboard (/dashboard)**  
A single static page with no build step. After the user enters the read key it shows a fleet overview (one card per truck with state, latest temperature and a sparkline), a temperature chart per truck with the safe band, limit and critical lines, alert episodes shaded by severity, ignored blips, sensor-silence periods and bridged missing readings, and an alert feed with severity, reason, summary and event history. With the ingest key it can upload a readings file. In demo mode (`DEMO_MODE=true`, off by default) it can also load the bundled seed or edge-case data, optionally shuffled, and reset the store.

### Alert explanation and summary

Each alert carries two texts. The *reason* is a precise, rule-level explanation (example in Section 2.3). The *summary* is a one-sentence, plain-language version for operations staff, with a suggested first action (for a warm excursion: check the reefer unit, setpoint and door seals). Summaries are produced from a fixed template, limited to 280 characters, and never influence whether an alert fires. They therefore work offline and when third-party APIs are unavailable. An `LLM_API_KEY` placeholder is reserved in `.env.example` for a future rewrite step; it is not read by the current code.

## 7. Production Deployment on AWS

### Purpose

The delivered container is a single node, sufficient for about ten times a 1,000-truck fleet (an estimate, see Section 7.3). This section outlines, at a high level, how the same design would run as a managed and horizontally scalable deployment on AWS (Figure (aws-deployment)). It is a target architecture: it has not been deployed, because no paid AWS account is available.

> **Figure (aws-deployment).** High-level target deployment on AWS. Trucks send readings to IoT Core, which forwards them to a Kinesis stream partitioned by truck_id. An alert-engine Lambda processes each truck’s readings in order, keeps live state in DynamoDB, writes alert history to S3 and publishes alert events to SNS, which notifies the ops team. Raw readings are archived to S3. Records that repeatedly fail go to an SQS dead-letter queue. CloudWatch collects logs and metrics and alarms on failures. Source: `docs/design/diagrams/aws-deployment.puml`.

### How it works

1.  **Ingestion.** Trucks send readings to AWS IoT Core, a managed and authenticated entry point for devices. Readings are forwarded to a Kinesis stream partitioned by truck, so each truck’s readings stay in order.

2.  **Evaluation.** The alert engine runs as a Lambda function using the same validation and rule code as the delivered service. It keeps each truck’s current state in DynamoDB.

3.  **Storage.** Raw readings and alert history are written to S3 rather than a database. They are append-only and rarely read, so S3 keeps them durably and cheaply and can be queried for audits when needed. Only the small, frequently updated live state is kept in DynamoDB.

4.  **Notification.** Alert events are published to SNS, which notifies the operations team.

5.  **Failure handling and monitoring.** Records that still fail after retries go to an SQS dead-letter queue instead of blocking the stream, so they can be inspected and reprocessed. CloudWatch collects logs and metrics and raises an alarm when the dead-letter queue is not empty or processing falls behind.

### Scaling

1,000 trucks reporting every 5 minutes produce about 3.3 readings per second, and ten times that is about 33 per second, which is small for a managed stream. Because no state is shared between trucks, capacity grows by adding stream partitions and engine instances, while partitioning by truck keeps each truck’s readings in order.

### Security

Each component gets only the permissions it needs through IAM roles, data is encrypted at rest, devices authenticate individually, and any third-party credentials are kept in AWS Secrets Manager rather than in code.

## 8. Design Decisions and Trade-offs

1.  **Deterministic rules instead of a learned anomaly model.** Every alert in a pharmaceutical cold chain must be explainable to an auditor in terms of a limit and a duration, and 54 unlabelled readings cannot train or validate a model. Rules give an exact, testable reason for every alert. *Cost:* the rules cannot learn route- or truck-specific behaviour; thresholds must be tuned by people until labelled incident data exists.

2.  **A sustain window with gap bridging and hysteresis instead of alerting on each reading.** Requiring 15 minutes out of range removes blips such as door openings, which are the source of the current alert fatigue. Bridging gaps of up to 10 minutes ensures one dropped reading does not hide an excursion, which is exactly the T-04 case. Clearing at 7.5 °C for 10 minutes stops one oscillating truck from producing a stream of alerts. *Cost:* up to 15 minutes of detection latency (mitigated by the critical fast path), two short excursions around one missing reading can merge into one, and an alert stays open up to 10 minutes after the temperature recovers.

3.  **Replay from stored readings instead of incremental state updates.** Treating the engine as a pure function of a truck’s readings makes late, shuffled and duplicated data produce the same result by construction, makes crash recovery trivial, and allows the property test that any ordering of the input yields identical alerts. *Cost:* each update re-reads the truck’s history. This is negligible at the dataset’s scale but grows with retention, so a production deployment would bound the replay window.

4.  **Templated summaries instead of LLM-generated text.** A template gives the same wording every time, needs no network call, cannot leak data to a third party and cannot affect alert decisions. The service therefore behaves identically if external APIs are banned, rate-limited or down. *Cost:* the wording is less natural and cannot adapt to context such as route or cargo owner. An LLM rewrite can be added later, with the template as the fallback.

## 9. Security and Privacy

### Authentication and access control

Every data endpoint requires an `X-API-Key` header. Keys are configured in two scopes: the ingest key can only post readings and the read key can only read. Keys are compared in constant time. A missing or unknown key returns 401, a key of the wrong scope returns 403, and if no keys are configured the protected endpoints return 503 rather than becoming open. Health endpoints need no key and return no sensor data. The dashboard page itself contains no data and is served with a restrictive Content-Security-Policy; the demo loader and reset endpoints exist only when demo mode is switched on and still require the ingest key.

### Secrets

Keys and settings are supplied only through environment variables; `.env.example` lists their names without values. Nothing secret is stored in the repository or the image. Deployment instructions generate keys with a cryptographically secure generator and keep them in the hosting platform’s secret store.

### Input validation

Requests are validated with Pydantic schemas, a batch is limited to 1,000 readings, and every field is checked against the data quality rules before it is stored. Invalid rows never reach the database or the engine.

### Data protection and privacy

The service processes truck identifiers and sensor values only. It holds no driver names, no customer names and no location data. Adding GPS or driver data would bring the system into the scope of personal-data regulation and would require a privacy review before collection. No data is sent to any third party.

### Runtime hardening

The container image is based on `python:3.12-slim`, runs as an unprivileged user (uid 10001) and declares a health check. Dependencies are pinned in `requirements.txt`. TLS is terminated by the hosting platform.

## 10. Testing and Verification

### Strategy

The test suite (96 tests, under 3 seconds) is organised by what it proves rather than by module:

**Dataset**  
One test per truck asserts the outcome in Table 1, including fire times, durations and the bridged 08:35 gap.

**Rule boundaries**  
Exactly 8.0 °C and exactly 2.0 °C are in range; exactly 15 minutes alerts and 14 minutes 59 seconds does not; a 10-minute gap is bridged and an 11-minute gap ends the episode; exactly 10 minutes without data is not silence.

**Lifecycle**  
Flapping around 8.0 °C and through the clear level gives one alert; a reading between 7.5 and 8.0 °C resets recovery; a gap during recovery restarts the clear timer; a new episode after resolution is a new alert; a single critical spike does not use the fast path; escalation happens in place.

**Data quality**  
Exact and conflicting duplicates, invalid fields, future timestamps, time-zone conversion and interleaved trucks.

**Properties**  
Hypothesis generates random series and permutations and asserts that any ordering yields identical alerts; replay is idempotent and alert identifiers are stable.

**API**  
401, 403, 422 and 503 responses; partial batches; idempotent re-posting; one reading at a time in random order gives the same alerts as the batch; a late reading that moves an episode start replaces the alert; state survives a restart; the unique open-alert index rejects a second open alert.

**Dashboard**  
The page is served with its security headers and holds no data; the chart endpoint returns readings, profile limits and ignored blips; demo endpoints are absent unless demo mode is on and require the ingest key; a shuffled demo load gives the expected three alerts.

**CLI and summary**  
Golden-file comparison of the report on the seed data; summaries for each alert type; summaries never change alert decisions.

**Starter defects**  
Two tests run the original `alert_utils.py` and assert that it misses T-04 and T-05.

### Continuous integration

GitHub Actions runs on every push and pull request. The first job runs `ruff`, the full test suite and the CLI against the seed data. The second job builds the container, starts it, posts the seed readings through the API and asserts that exactly three alerts are open.

### How to verify

`pip install -r requirements-dev.txt`, then `pytest` runs the suite, and `python -m coldchain run data/sensor_readings.json` prints the report. `data/edge_cases.json` demonstrates freezing, the critical fast path, silence, dirty data and a full open-to-resolve lifecycle.

## 11. Operability and Reliability

### Observability

Every log line is a single JSON object with an event name and context such as truck and alert identifiers. Alert transitions, rejected rows, data conflicts, watchdog failures and missing configuration are logged as distinct events. `/health` reports counters for accepted, duplicate, rejected and conflicting readings and the number of replays, and `/ready` confirms the database answers.

### Failure behaviour

**Sender retries a batch**  
The upsert on (truck, timestamp) makes the retry a no-op; no duplicate reading or alert results.

**Database error**  
The batch transaction is rolled back and the API returns 503 so the sender retries.

**Service restart**  
State is recomputed from stored readings; nothing held only in memory is lost.

**Truck stops reporting**  
The watchdog, running every 60 seconds against the wall clock, opens `SENSOR_SILENT` after 10 minutes. Open temperature alerts remain open.

**Watchdog error**  
The error is logged and the loop continues at the next interval.

### Hosting

The service is configured entirely by environment variables and ships as one image. Deployment instructions are provided for Azure Container Apps, Google Cloud Run and Render (`deploy/README.md`, `render.yaml`). Each is limited to one replica, because SQLite has a single writer, and each loses the database on redeploy unless a persistent volume is mounted. A post-deployment smoke test checks `/health`, posts the seed data and expects three open alerts. When replaying historical files, silence checking is disabled (`WATCH_SILENCE=false`) so that old data is not reported as silent.

## 12. Risks and Mitigations

1.  **Thresholds do not match the real cargo.** A wrong limit either misses excursions or recreates alert fatigue. *Mitigation:* thresholds are per-profile configuration, validated at start-up, and unknown trucks fall back to the strictest profile.

2.  **A faulty sensor produces false readings.** *Mitigation:* physically impossible values are rejected, the critical fast path needs two consecutive readings, and conflicting duplicates resolve toward the safer (warmer) value.

3.  **Loss of the single-node database.** On free hosting the SQLite file is lost on redeploy, and one node is a single point of failure. *Mitigation:* a persistent volume for the delivered service; for production, the AWS design keeps the system of record in S3 and state in DynamoDB.

4.  **Silence detection depends on the service running.** If the process stops, silent trucks are not reported. *Mitigation:* the container health check and platform restart policy; on AWS, the watchdog is a scheduled function with a heartbeat alarm.

## 13. Requirements Traceability

| **Requirement**                           | **Implementation**                                         | **Verification**                         |
|:------------------------------------------|:-----------------------------------------------------------|:-----------------------------------------|
| Alert only on sustained issues, per truck | `engine.py`: 15-minute window by timestamps                | Dataset tests; 15-minute boundary tests  |
| No alert on brief blips                   | `engine.py`: PENDING state, suppressed episodes            | T-02 test                                |
| No repeated alerts for one issue          | `engine.py` hysteresis; `store.py` unique open-alert index | Flapping, replay and re-post tests       |
| Define “too warm” and “too long”          | `config/profiles.yaml`, `config.py`                        | Profile tests                            |
| Handle gaps and silence                   | `engine.py` gap bridging; watchdog in `api.py`             | T-04, 10 versus 11 minute, silence tests |
| Handle out-of-order and duplicate data    | `ingest.py`; replay in `service.py`                        | T-05, property and late-reading tests    |
| Clear list of alerts and reasons          | `cli.py`; reason text in `engine.py`                       | Golden report test                       |
| Readable summary (bonus)                  | `summary.py`                                               | Summary tests                            |
| Cloud readiness                           | `Dockerfile`, `deploy/`, `render.yaml`                     | Container smoke test in CI               |
| Security, testing, operability            | `api.py`, `logs.py`, CI workflow                           | API tests, CI                            |
| Operator view and demo                    | `static/dashboard.html`, `api.py`                          | Dashboard tests                          |

Mapping from requirements to code and tests.

## 14. Limitations and Future Work

### Current limitations

The service runs on a single node with a single SQLite writer. Replay reads a truck’s full history. Alerts are retrieved through the API rather than pushed. Humidity is validated and stored but not alerted on, because no limit was specified. The service is not yet hosted.

### With more time

Push notifications through email or a chat channel, with an acknowledge-and-assign workflow. A conversational assistant for operations staff (for example, “which truck had the most incidents this year”) that may only call a fixed set of read-only query functions, never free-form SQL; this is deferred until it is known which chat platform Nimbus uses. A bounded replay window, and alert acknowledgement from the dashboard.

### With more data

Labelled incidents would allow thresholds to be tuned per cargo and route, and precision and recall to be measured. Reefer telemetry (door state, compressor state, setpoint) would allow the summary to state a probable cause. Cumulative exposure rules would capture repeated short excursions: T-04 spends 25 minutes above 8.0 °C across two episodes, of which only the second alerts today.

### With more budget

The AWS deployment of Section 7, on-call paging integration, and a second region for disaster recovery.

## 15. Open Questions for the Customer

1.  Which cargo profile does each truck carry, and do profiles change per trip?

2.  Who receives alerts, through which channel, and must alerts be acknowledged?

3.  Which regulatory regime applies to the pharmaceutical loads (for example EU GDP or US FDA), and what retention period is required?

4.  In which time zone do the sensors report, and how late does data arrive in practice?
