FROM python:3.12-slim

WORKDIR /app

COPY src/ ./src/
COPY README.md LICENSE ./

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 hoteldesk \
    && mkdir -p /data \
    && chown hoteldesk:hoteldesk /data

USER hoteldesk
VOLUME ["/data"]
EXPOSE 8765

# The server binds 0.0.0.0 inside the container, so a token is mandatory:
#   docker run -e HOTELDESK_TOKEN=choose-a-long-random-token -p 8765:8765 ...
# Without HOTELDESK_TOKEN the server refuses to start exposed, by design.
CMD ["python", "-m", "hoteldesk", "--db", "/data/hoteldesk.db", "serve", \
     "--host", "0.0.0.0", "--port", "8765"]
