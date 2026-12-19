# SystemDesk Ops — קונטיינר מקומי, stdlib בלבד (אין pip install של תלויות)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app
COPY src/ ./src/

# משתמש לא-root; הנתונים ב-volume נפרד /data
RUN useradd --create-home --uid 10001 systemdesk \
    && mkdir -p /data \
    && chown -R systemdesk:systemdesk /app /data
USER systemdesk

VOLUME ["/data"]
EXPOSE 8000

# בתוך הקונטיינר מאזינים ל-0.0.0.0 כדי שהפורט יפורסם למארח;
# במארח יש לפרסם רק ל-127.0.0.1:  docker run -p 127.0.0.1:8000:8000 ...
# להגנה בטוקן: -e SYSTEMDESK_TOKEN=... והוספת --token-env SYSTEMDESK_TOKEN
ENTRYPOINT ["python3", "-m", "systemdesk", "--db", "/data/systemdesk.db"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
