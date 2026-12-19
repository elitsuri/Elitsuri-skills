# MenuDesk - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t menudesk .
# Run:    docker run --rm -p 8000:8000 \
#           -e MENUDESK_TOKEN=<your-token> \
#           -v menudesk-data:/data menudesk
#
# MENUDESK_TOKEN is required at runtime (never baked into the image,
# never a CLI argument); the server refuses to start without it.
# The database lives on the /data volume. The server binds 0.0.0.0
# inside the container, but the Host-header allowlist stays
# loopback-only by default (DNS-rebinding protection); pass
# --allowed-host <hostname> when reached under another name.
# There is no unauthenticated health endpoint by design.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app
COPY src/ /app/src/

RUN useradd --system --create-home --uid 10001 menudesk \
    && mkdir -p /data \
    && chown -R menudesk:menudesk /app /data
USER menudesk

VOLUME ["/data"]
EXPOSE 8000

CMD ["python", "-m", "menudesk", "--db", "/data/menudesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
