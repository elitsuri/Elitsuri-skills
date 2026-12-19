FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONSTRUCTIONDESK_DB=/data/constructiondesk.db

RUN useradd --create-home --uid 10001 constructiondesk \
    && mkdir -p /data \
    && chown constructiondesk:constructiondesk /data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

USER constructiondesk
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/login', timeout=4)" || exit 1

# The server binds 0.0.0.0 inside the container (required for Docker port
# publishing), so CONSTRUCTIONDESK_TOKEN must be set at runtime to a strong
# token (24+ characters, 8+ distinct), for example:
#   -e CONSTRUCTIONDESK_TOKEN=choose-a-long-random-token-42
# Publish on the host loopback (-p 127.0.0.1:8765:8765) unless LAN access is
# intended; behind a TLS reverse proxy also set CONSTRUCTIONDESK_COOKIE_SECURE=1.
CMD ["constructiondesk", "serve", "--host", "0.0.0.0", "--port", "8765"]
