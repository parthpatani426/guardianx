FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GUARDIANX_WEB_DIR=/srv/guardianx/web \
    GUARDIANX_DB_PATH=/data/guardianx.db

WORKDIR /srv/guardianx

COPY backend/requirements.txt backend/requirements-postgres.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt -r backend/requirements-postgres.txt

COPY backend backend
COPY web web

RUN useradd --system --uid 10001 guardianx \
    && mkdir -p /data \
    && chown -R guardianx /data /srv/guardianx
USER guardianx

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

WORKDIR /srv/guardianx/backend
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
