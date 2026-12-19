FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
VOLUME ["/data"]
EXPOSE 8765
# Provide REALTYDESK_TOKEN (>=16 chars) at run time; bind inside container.
CMD ["realtydesk", "--db", "/data/realtydesk.db", "serve", "--host", "0.0.0.0", "--port", "8765"]
