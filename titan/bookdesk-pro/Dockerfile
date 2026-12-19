# BookDesk Pro - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t bookdesk-pro .
# Run:    docker run --rm -p 8000:8000 \
#           -e BOOKDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" \
#           -v bookdesk-data:/data bookdesk-pro
#
# BOOKDESK_TOKEN is required at runtime (never baked into the image and
# never passed as a CLI argument); the server refuses to start without it.
# The database lives on the /data volume so it survives container restarts.
# The server binds 0.0.0.0 inside the container so the published port is
# reachable, but the Host-header allowlist stays loopback-only by default
# (DNS-rebinding protection). When the UI is reached under another
# hostname (reverse proxy, custom DNS), pass it explicitly, for example:
#   docker run ... bookdesk-pro --db /data/bookdesk.db serve \
#       --host 0.0.0.0 --port 8000 --allowed-host bookings.example.com
# Healthcheck note: there is no unauthenticated health endpoint by design.
# Probe TCP port 8000, or request /login with an allowed Host header and
# expect HTTP 200; do not put the token in a healthcheck command.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# Copy only the application source; docs/tests are not needed at runtime.
COPY src/ /app/src/

# Run as a non-root user that owns the data volume mount point.
RUN useradd --system --create-home --uid 10001 bookdesk \
    && mkdir -p /data \
    && chown -R bookdesk:bookdesk /app /data
USER bookdesk

VOLUME ["/data"]
EXPOSE 8000

# Global --db comes before the subcommand. Token comes from the
# BOOKDESK_TOKEN environment variable only.
CMD ["python", "-m", "bookdesk", "--db", "/data/bookdesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
