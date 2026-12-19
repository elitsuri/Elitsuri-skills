# GarageDesk Pro - local-first auto workshop management.
#
# The web interface requires an access token. Set GARAGEDESK_TOKEN
# to a long random value before starting the container; without it a
# token is generated and printed once to the container log.
#
# Example:
#   docker build -t garagedesk-pro .
#   docker run --rm -p 127.0.0.1:8765:8765 \
#     -e GARAGEDESK_TOKEN=<redacted> \
#     -v garagedesk-data:/data garagedesk-pro
#   Then open http://127.0.0.1:8765/?token=<redacted>
#
# Bind the published port to 127.0.0.1 as shown. Do not expose this
# service directly to the internet; see docs/SECURITY.md.

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN python -m pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 garagedesk \
    && mkdir -p /data \
    && chown -R garagedesk:garagedesk /data /app

USER garagedesk

VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import socket; s=socket.create_connection(('127.0.0.1',8765),3); s.close()"

# Inside the container the server must listen on all interfaces so the
# published port can reach it; restrict exposure on the host side by
# publishing to 127.0.0.1 only (see example above).
CMD ["garagedesk", "--db", "/data/garagedesk.db", "serve", "--host", "0.0.0.0", "--port", "8765"]
