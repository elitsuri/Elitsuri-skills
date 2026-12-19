# StockDesk Pro — local Docker image.
# The server listens on 0.0.0.0 inside the container, so an environment token is required:
#   docker build -t stockdesk-pro .
#   docker run --rm -p 8000:8000 -e STOCKDESK_TOKEN=<redacted>
#       -v stockdesk-data:/data stockdesk-pro
# Without STOCKDESK_TOKEN the server refuses to start (no dashboard exposure without a token).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STOCKDESK_DB=/data/stockdesk.db

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 stockdesk \
    && mkdir -p /data \
    && chown -R stockdesk:stockdesk /data /app

USER stockdesk
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
    CMD python3 -c "import socket; socket.create_connection(('127.0.0.1', 8000), 2).close()" || exit 1

# The token comes from the environment only (the CLI reads STOCKDESK_TOKEN itself) —
# never passed via argv, where it would show in ps/logs. No secret in this file.
CMD ["sh", "-c", "exec stockdesk --db \"${STOCKDESK_DB:-/data/stockdesk.db}\" serve --host 0.0.0.0 --port \"${PORT:-8000}\""]
