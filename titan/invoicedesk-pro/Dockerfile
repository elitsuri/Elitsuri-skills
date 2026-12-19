# InvoiceDesk Pro container image.
#
# The web token is never baked into the image.  It must be supplied at
# runtime, for example:
#   docker run -e INVOICEDESK_TOKEN='<at least 16 characters>' \
#       -v invoicedesk-data:/data -p 127.0.0.1:8000:8000 invoicedesk-pro
# Without INVOICEDESK_TOKEN the CLI refuses to start the server.
#
# The server binds 0.0.0.0 inside the container only.  The Host-header
# allowlist (127.0.0.1 / localhost / [::1]) still applies, so publish the
# port on the host loopback interface or put a reverse proxy in front
# that forwards a loopback Host header.  See docs/SECURITY.md.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install the package (zero runtime dependencies, standard library only).
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 invoicedesk \
    && mkdir -p /data \
    && chown invoicedesk:invoicedesk /data

USER invoicedesk

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4)" || exit 1

CMD ["invoicedesk", "--db", "/data/invoicedesk.db", "serve", "--host", "0.0.0.0", "--port", "8000"]
