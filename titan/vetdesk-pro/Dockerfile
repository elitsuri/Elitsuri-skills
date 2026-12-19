FROM python:3.12-slim

WORKDIR /app

COPY src/ ./src/
COPY README.md LICENSE ./

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 vetdesk \
    && mkdir -p /data \
    && chown vetdesk:vetdesk /data

USER vetdesk
VOLUME ["/data"]
EXPOSE 8765

# Set a strong VETDESK_TOKEN in the environment before exposing this port.
# Without it, a random token is generated and printed once at startup.
CMD ["python", "-m", "vetdesk", "--db", "/data/vetdesk.db", "serve", \
     "--host", "0.0.0.0", "--port", "8765"]
