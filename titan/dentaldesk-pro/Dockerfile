FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DENTALDESK_DB=/data/dentaldesk.db

RUN useradd --create-home --uid 10001 dentaldesk \
    && mkdir -p /data \
    && chown dentaldesk:dentaldesk /data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

USER dentaldesk
VOLUME ["/data"]
EXPOSE 8765

# DENTALDESK_TOKEN must be set at runtime (for example via -e DENTALDESK_TOKEN=...).
# The server refuses to bind a non-loopback address without a token.
CMD ["dentaldesk", "serve", "--host", "0.0.0.0", "--port", "8765"]
