# ChildcareDesk Pro — local-first childcare management.
#
# The web interface requires an access token. Set CHILDCAREDESK_TOKEN
# to a long random value before starting the container; without it a
# token is generated and printed once to the container log.
#
# Example:
#   docker build -t childcaredesk-pro .
#   docker run --rm -p 127.0.0.1:8772:8772 \
#     -e CHILDCAREDESK_TOKEN=change-me-to-a-long-random-token \
#     -v childcaredesk-data:/data childcaredesk-pro
#   Then open http://127.0.0.1:8772/?token=change-me-to-a-long-random-token
#
# Bind the published port to 127.0.0.1 as shown. Do not expose this
# service directly to the internet; see docs/SECURITY.md.

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHILDCAREDESK_DB=/data/childcaredesk.db

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN python -m pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 childcaredesk \
    && mkdir -p /data \
    && chown -R childcaredesk:childcaredesk /data /app

USER childcaredesk

VOLUME ["/data"]
EXPOSE 8772

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import socket; s=socket.create_connection(('127.0.0.1',8772),3); s.close()"

# Inside the container the server must listen on all interfaces so the
# published port can reach it; restrict exposure on the host side by
# publishing to 127.0.0.1 only (see example above).
CMD ["childcaredesk", "--db", "/data/childcaredesk.db", "serve", "--host", "0.0.0.0", "--port", "8772"]
