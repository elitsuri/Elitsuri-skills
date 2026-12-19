# SalonDesk Pro - local web dashboard in a container.
# The server binds 0.0.0.0 inside the container; publish the port
# to 127.0.0.1 only (as below) unless you mean to expose it on the
# LAN. Set your own
# token: pass -e SALONDESK_TOKEN=<long-random-token> (24+
# characters recommended) when you run the container. Without it
# a random token is generated and printed in the container logs.
# See docs/SECURITY.md.
# Example:
#   docker build -t salondesk-pro .
#   docker run --rm -p 127.0.0.1:8765:8765 \
#     -e SALONDESK_TOKEN=<long-random-token> \
#     -v salondesk-data:/data salondesk-pro
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 salondesk \
    && mkdir -p /data \
    && chown salondesk:salondesk /data

USER salondesk
VOLUME ["/data"]
EXPOSE 8765

CMD ["salondesk", "--db", "/data/salondesk.db", "serve", "--host", "0.0.0.0", "--port", "8765"]
