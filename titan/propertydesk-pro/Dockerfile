# PropertyDesk Pro - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t propertydesk-pro .
# Run:    docker run --rm -p 127.0.0.1:8765:8765 \
#           -e PROPERTYDESK_TOKEN='<paste-generated-token-here>' \
#           -v propertydesk-data:/data propertydesk-pro
#
# The access token is supplied via the PROPERTYDESK_TOKEN environment
# variable (never baked into the image, never a CLI argument). It is
# required: the server binds 0.0.0.0 inside the container, and a
# non-loopback bind without PROPERTYDESK_TOKEN refuses to start (no
# generated-token fallback).
# The database lives on the /data volume so it survives restarts.
# The server binds 0.0.0.0 inside the container so the published port
# is reachable; only publish the port on networks you trust, and put
# TLS in front of it before exposing it beyond localhost.
# Healthcheck note: there is no unauthenticated health endpoint by
# design. Probe TCP port 8765; do not put the token in a healthcheck.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# Copy only the application source; docs/tests are not needed at runtime.
COPY src/ /app/src/

# Run as a non-root user that owns the data volume mount point.
RUN useradd --system --create-home --uid 10001 propertydesk \
    && mkdir -p /data \
    && chown -R propertydesk:propertydesk /app /data
USER propertydesk

VOLUME ["/data"]
EXPOSE 8765

# Global --db comes before the subcommand. Token must come from the
# PROPERTYDESK_TOKEN environment variable (required on this bind).
CMD ["python", "-m", "propertydesk", "--db", "/data/propertydesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8765"]
