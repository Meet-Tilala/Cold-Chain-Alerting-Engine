# Deployment

One Docker image (`Dockerfile`), configured only through environment variables
(see `.env.example`). Nothing here has been deployed yet: the hosting choice is open.

Before any deploy: generate two keys and keep them in the platform's secret store.

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # once for INGEST, once for READ
```

## Option A: Azure Container Apps (hyperscaler, Azure for Students credit)

Scales to zero; secrets are injected as environment variables.

```bash
az login
az group create -n coldchain-rg -l centralindia
az containerapp env create -n coldchain-env -g coldchain-rg -l centralindia
az containerapp up -n coldchain -g coldchain-rg --environment coldchain-env \
  --source . --ingress external --target-port 8000
az containerapp secret set -n coldchain -g coldchain-rg \
  --secrets ingest-key=<INGEST_KEY> read-key=<READ_KEY>
az containerapp update -n coldchain -g coldchain-rg \
  --set-env-vars INGEST_API_KEY=secretref:ingest-key READ_API_KEY=secretref:read-key \
                 WATCH_SILENCE=false DB_PATH=/tmp/coldchain.db \
  --min-replicas 0 --max-replicas 1
```

`--max-replicas 1` because SQLite is a single-node store. For data that survives
restarts, mount an Azure Files volume at `/data` (and use `DB_PATH=/data/coldchain.db`)
or move to managed Postgres.

## Option B: Google Cloud Run (hyperscaler, free tier)

```bash
gcloud run deploy coldchain --source . --region asia-south1 --allow-unauthenticated \
  --max-instances 1 --set-env-vars WATCH_SILENCE=false,DB_PATH=/tmp/coldchain.db \
  --set-secrets INGEST_API_KEY=coldchain-ingest:latest,READ_API_KEY=coldchain-read:latest
```

`--allow-unauthenticated` only opens the network path; every data endpoint still
needs an API key. `/tmp` on Cloud Run is in-memory and resets on a new instance.

## Option C: Render (free fallback, no card needed)

Connect the repository in Render and it reads `render.yaml` at the repo root.
Set `INGEST_API_KEY` and `READ_API_KEY` in the dashboard. Free services sleep when
idle (first request takes about a minute) and have no persistent disk.

## Dashboard

Open `https://<your-host>/dashboard` and enter the read key (and the ingest key to load or upload data).
Set `DEMO_MODE=true` on a demo host to get the "load case-study data", "load edge cases" and "reset" buttons.

## Smoke test after any deploy

```bash
URL=https://<your-host>
curl -fs $URL/health
python scripts/post_readings.py data/sensor_readings.json --url $URL --key <INGEST_KEY>
curl -fs -H "X-API-Key: <READ_KEY>" "$URL/alerts?status=OPEN"     # expect 3 open alerts
```

## Runbook

| Task | How |
|---|---|
| Rotate a key | Set `INGEST_API_KEY=old,new`, move senders to `new`, then set `INGEST_API_KEY=new` |
| Rebuild state | Restart: state is rebuilt from stored readings on start-up |
| Retry after an error | `POST /readings` is idempotent; resend the same batch |
| Replay historical data | Run with `WATCH_SILENCE=false`, otherwise old trucks show `SENSOR_SILENT` |
| Production at scale | See the AWS target design in `SOLUTION_DESIGN.md` (section 7); not deployed |
