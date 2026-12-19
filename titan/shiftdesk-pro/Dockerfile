# ShiftDesk Pro - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t shiftdesk-pro .
# Run:    docker run --rm -p 8000:8000 \
#           -e SHIFT_DESK_TOKEN="<a long random value>" \
#           -v shiftdesk-data:/data shiftdesk-pro
#
# SHIFT_DESK_TOKEN is required at runtime (never baked into the image and
# never passed as a CLI argument); the server refuses to start without it.
# The database lives on the /data volume so it survives container restarts.
# The Host-header allowlist stays loopback-only by default: when the UI is
# reached under another hostname (reverse proxy, custom DNS), pass it
# explicitly, for example:
#   docker run ... shiftdesk-pro serve --host 0.0.0.0 --port 8000 \
#       --allowed-host shifts.example.com
# (the --db flag must come before the subcommand; see README.md).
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
RUN useradd --system --create-home --uid 10001 shiftdesk \
    && mkdir -p /data \
    && chown -R shiftdesk:shiftdesk /app /data
USER shiftdesk

VOLUME ["/data"]
EXPOSE 8000

# Global --db comes before the subcommand. Token comes from the
# SHIFT_DESK_TOKEN environment variable only.
CMD ["python", "-m", "shiftdesk", "--db", "/data/shiftdesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
