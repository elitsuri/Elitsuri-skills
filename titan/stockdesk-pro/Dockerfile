# StockDesk Pro — תמונת Docker מקומית.
# השרת מאזין על 0.0.0.0 בתוך הקונטיינר, ולכן חובה טוקן מהסביבה:
#   docker build -t stockdesk-pro .
#   docker run --rm -p 8000:8000 -e STOCKDESK_TOKEN='<טוקן-חזק>' \
#       -v stockdesk-data:/data stockdesk-pro
# בלי STOCKDESK_TOKEN השרת מסרב לעלות (אין חשיפת דשבורד לרשת בלי טוקן).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STOCKDESK_DB=/data/stockdesk.db

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 stockdesk \
    && mkdir -p /data \
    && chown -R stockdesk:stockdesk /data /app

USER stockdesk
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
    CMD python3 -c "import socket; socket.create_connection(('127.0.0.1', 8000), 2).close()" || exit 1

# הטוקן מגיע מהסביבה בלבד (ה־CLI קורא STOCKDESK_TOKEN בעצמו) —
# לא מועבר ב־argv, שם הוא היה נראה ב־ps/בלוגים. אין סוד בקובץ הזה.
CMD ["sh", "-c", "exec stockdesk --db \"${STOCKDESK_DB:-/data/stockdesk.db}\" serve --host 0.0.0.0 --port \"${PORT:-8000}\""]
