# QuoteDesk - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t quotedesk .
# Run:    docker run --rm -p 8000:8000 \
#           -e QUOTEDESK_TOKEN=choose-a-long-random-token \
#           -v quotedesk-data:/data quotedesk
#
# QUOTEDESK_TOKEN is required at runtime (never baked into the image,
# never a CLI argument); the server refuses to start without it.
# The database lives on the /data volume. The Host-header allowlist
# stays loopback-only by default; pass --allowed-host for other names.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app
COPY src/ /app/src/

RUN useradd --system --create-home --uid 10001 quotedesk \
    && mkdir -p /data \
    && chown -R quotedesk:quotedesk /app /data
USER quotedesk

VOLUME ["/data"]
EXPOSE 8000

CMD ["python", "-m", "quotedesk", "--db", "/data/quotedesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
