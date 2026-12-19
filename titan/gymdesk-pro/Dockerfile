# GymDesk Pro - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t gymdesk-pro .
# Run:    docker run --rm -p 127.0.0.1:8765:8765 \
#           -e GYMDESK_TOKEN=<your-token> \
#           -v gymdesk-data:/data gymdesk-pro
#
# The access token is supplied via the GYMDESK_TOKEN environment
# variable (never baked into the image, never a CLI argument). It is
# required: the server binds 0.0.0.0 inside the container, and a
# non-loopback bind without GYMDESK_TOKEN refuses to start (no
# generated-token fallback). Generate a token with, for example:
#   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
# The database lives on the /data volume so it survives restarts.
# The server binds 0.0.0.0 inside the container so the published port
# is reachable; only publish the port on networks you trust, and put
# TLS in front of it before exposing it beyond localhost.
#
# Reverse proxies: GYMDESK_ALLOW_ANY_HOST=1 relaxes the Host-header
# allowlist and GYMDESK_COOKIE_SECURE=1 marks the login cookie Secure.
# Set them ONLY behind a trusted reverse proxy that terminates TLS
# and controls the Host header. Never publish the container port
# directly with GYMDESK_ALLOW_ANY_HOST=1 set: that removes the
# DNS-rebinding protection the allowlist provides.
#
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
RUN useradd --system --create-home --uid 10001 gymdesk \
    && mkdir -p /data \
    && chown -R gymdesk:gymdesk /app /data
USER gymdesk

VOLUME ["/data"]
EXPOSE 8765

# Global --db comes before the subcommand. Token must come from the
# GYMDESK_TOKEN environment variable (required on this bind).
CMD ["python", "-m", "gymdesk", "--db", "/data/gymdesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8765"]
