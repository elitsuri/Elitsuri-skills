# ClientBack - standard-library-only Python app, single SQLite file.
#
# Build:  docker build -t clientback .
# Run:    docker run --rm -p 8000:8000 \
#           -e CLIENTBACK_TOKEN=<your-16+-char-token> \
#           -v clientback-data:/data clientback
#
# CLIENTBACK_TOKEN is required at runtime (never baked into the image,
# never a CLI argument); the server refuses to start without it.
# The Host-header allowlist stays loopback-only by default
# (DNS-rebinding protection). Behind a reverse proxy, pass the public
# hostname explicitly:
#   docker run ... clientback --db /data/clientback.db serve \
#       --host 0.0.0.0 --port 8000 --allowed-host salon.example.com

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app
COPY src/ /app/src/

RUN useradd --system --create-home --uid 10001 clientback \
    && mkdir -p /data \
    && chown -R clientback:clientback /app /data
USER clientback

VOLUME ["/data"]
EXPOSE 8000

CMD ["python", "-m", "clientback", "--db", "/data/clientback.db", \
     "serve", "--host", "0.0.0.0", "--port", "8000"]
