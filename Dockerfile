# Cold-chain alerting engine: one small image, runs as a non-root user.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_PATH=/data/coldchain.db \
    PORT=8000

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY coldchain/ coldchain/
COPY config/ config/
COPY data/ data/

RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app /data
USER app
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health', timeout=2)"

# Cloud Run and Azure Container Apps inject PORT; default 8000.
CMD ["sh", "-c", "exec uvicorn coldchain.api:app --host 0.0.0.0 --port ${PORT} --no-access-log"]
