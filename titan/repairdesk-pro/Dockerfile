# RepairDesk Pro — local repair-shop management.
# Build:  docker build -t repairdesk-pro .
# Run:    docker run --rm -p 127.0.0.1:8765:8765 \
#           -e REPAIRDESK_TOKEN=change-me -v repairdesk-data:/data repairdesk-pro
# The web UI refuses to bind a non-loopback interface without a token,
# so REPAIRDESK_TOKEN must be set for the container entry point below.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 repairdesk \
    && mkdir -p /data \
    && chown repairdesk:repairdesk /data

USER repairdesk
VOLUME ["/data"]
EXPOSE 8765

ENTRYPOINT ["repairdesk", "--db", "/data/repairdesk.db"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765"]
