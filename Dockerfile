FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    curl && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt requirements.lightweight.txt ./
RUN pip install --no-cache-dir -r requirements.lock.txt

RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid app --no-create-home app && \
    mkdir -p /app/config /app/data && \
    chown -R app:app /app && \
    chmod -R 750 /app

COPY --chown=app:app src/ /app/src/
COPY --chown=app:app templates/ /app/templates/
RUN chmod -R 550 /app/src /app/templates  # Read and execute only

RUN mkdir -p /app/config /app/data && \
    chown app:app /app/config /app/data && \
    chmod 750 /app/config /app/data

ENV HOME=/tmp
USER 10001:10001

EXPOSE 8080

HEALTHCHECK --interval=43200s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:${PORT}/health || exit 1

CMD ["sh", "-c", "uvicorn src.main:app --host 0.0.0.0 --port ${PORT} --log-level info"]