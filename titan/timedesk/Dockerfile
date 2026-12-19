# TimeDesk - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t timedesk .
# Run:    docker run --rm -p 8000:8000 \
#           -e TIMEDESK_TOKEN=<a-long-random-token> \
#           -v timedesk-data:/data timedesk
#
# TIMEDESK_TOKEN is required at runtime (never baked into the image and
# never passed as a CLI argument); the server refuses to start without
# it. The database lives on the /data volume so it survives restarts.
# The server binds 0.0.0.0 inside the container so the published port
# is reachable, but the Host-header allowlist stays loopback-only by
# default (DNS-rebinding protection). When the UI is reached under
# another hostname, pass it explicitly, for example:
#   docker run ... timedesk --db /data/timedesk.db serve \
#       --host 0.0.0.0 --port 8000 --allowed-host time.example.com
# There is no unauthenticated health endpoint by design; probe the TCP
# port, or request /login with an allowed Host header and expect 200.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY src/ /app/src/

RUN useradd --system --create-home --uid 10001 timedesk \
    && mkdir -p /data \
    && chown -R timedesk:timedesk /app /data
USER timedesk

VOLUME ["/data"]
EXPOSE 8000

CMD ["python", "-m", "timedesk", "--db", "/data/timedesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
