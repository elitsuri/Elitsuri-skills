# ProfitDesk - standard-library-only Python app, single SQLite file.
# Build:  docker build -t profitdesk .
# Run:    docker run --rm -p 8000:8000 -e PROFITDESK_TOKEN=<16+ chars> \
#           -v profitdesk-data:/data profitdesk
# The token is required at runtime, never baked into the image and
# never passed as a CLI argument. The Host allowlist stays loopback
# by default; pass --allowed-host for other hostnames. There is no
# unauthenticated health endpoint by design.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src
WORKDIR /app
COPY src/ /app/src/
RUN useradd --system --create-home --uid 10001 profitdesk \
    && mkdir -p /data && chown -R profitdesk:profitdesk /app /data
USER profitdesk
VOLUME ["/data"]
EXPOSE 8000
CMD ["python", "-m", "profitdesk", "--db", "/data/profitdesk.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
