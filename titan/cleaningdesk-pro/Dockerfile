FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd -m app && mkdir -p /data && chown app /data
USER app
ENV CLEANINGDESK_DB=/data/cleaningdesk.db
# Set CLEANINGDESK_TOKEN before exposing the port; keep it behind your
# own authenticated reverse proxy if it leaves localhost.
EXPOSE 8765
CMD ["cleaningdesk", "serve", "--host", "0.0.0.0", "--port", "8765"]
