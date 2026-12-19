# PharmacyDesk Pro - local-first pharmacy management
# Price: $49. License: MIT, TITAN Software Labs.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PHARMACYDESK_DB=/data/pharmacydesk.db

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY docs ./docs
COPY examples ./examples

RUN pip install --no-cache-dir . \
    && mkdir -p /data \
    && adduser --disabled-password --gecos "" pharmacydesk \
    && chown -R pharmacydesk:pharmacydesk /data /app

USER pharmacydesk
VOLUME ["/data"]
EXPOSE 8771

# Set PHARMACYDESK_TOKEN before binding beyond loopback; the server
# refuses a non-localhost bind without a token.
CMD ["pharmacydesk", "serve", "--host", "0.0.0.0", "--port", "8771"]
