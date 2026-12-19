# TutorDesk Pro — stdlib-only, local-first. No network needed at runtime.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# Copy only what the app needs; data lives in a mounted volume.
COPY pyproject.toml README.md ./
COPY src ./src

RUN python -m pip install --no-cache-dir --no-deps . \
    && useradd --create-home --uid 10001 tutordesk \
    && mkdir -p /data \
    && chown -R tutordesk:tutordesk /data /app

USER tutordesk
VOLUME ["/data"]
EXPOSE 8000

# Default: web UI. In a container 0.0.0.0 is required for port publishing,
# so a non-empty TUTORDESK_TOKEN is mandatory: the entrypoint refuses to
# start `serve` without it, and the CMD passes --token-env TUTORDESK_TOKEN.
# Still publish to localhost only (docker run -p 127.0.0.1:8000:8000 ...).
# Healthcheck hits the local /health endpoint using stdlib only.
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" || exit 1

ENTRYPOINT ["sh", "-c", "if [ \"$1\" = serve ] && [ -z \"$TUTORDESK_TOKEN\" ]; then echo 'שגיאה: חובה להגדיר משתנה סביבה TUTORDESK_TOKEN לא-ריק כדי להפעיל את השרת' >&2; exit 2; fi; exec tutordesk --db /data/tutordesk.db \"$@\"", "sh"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000", "--token-env", "TUTORDESK_TOKEN"]
