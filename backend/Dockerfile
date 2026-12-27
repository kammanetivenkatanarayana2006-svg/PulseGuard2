# PulseGuard backend — Python 3.11 (the version pinned requirements target).
# Single process by design: the scheduler/rate limiter are process-local,
# so this image must run exactly one replica with one worker (see
# docs/DEPLOYMENT.md). Secrets arrive via environment only, never baked in.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Preserve the `backend` package layout: application code imports
# `backend.*` absolutely, so modules must land in /app/backend/.
COPY . /app/backend

# Run unprivileged. Docker-socket remediation, when enabled via the
# docker-compose.docker.yaml override, additionally needs socket access
# (group `docker` on the host socket) — see docs/DEPLOYMENT.md.
RUN useradd --create-home --uid 10001 pulseguard \
    && chown -R pulseguard:pulseguard /app
USER pulseguard

ENV PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health', timeout=3)"]

# Exactly one worker — see SINGLE_INSTANCE_ATTESTED in deployment docs.
# Honor the platform-provided PORT (Render injects 10000); default to 8000
# for Docker Compose and local use. Always bind 0.0.0.0 inside the container.
CMD ["sh", "-c", "exec python -m uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
