# syntax=docker/dockerfile:1
FROM python:3.15-slim

ARG UID=1000
ARG GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    FDB_HOME=/app/data \
    FDB_UI_LOG=/app/data/logs/ui.log

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid "${GID}" app \
 && useradd --uid "${UID}" --gid app --create-home app

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=app:app . .
COPY --chown=app:app docker/entrypoint.sh /usr/local/bin/fdb-ui-entrypoint

# learned.json is persistent, but must be readable through the CLI's normal
# path. Keep the shipped copy as a default and expose the data copy through
# /app/learned.json. The entrypoint recreates the data file when the volume is
# empty, before Python imports the module.
RUN chmod 755 /usr/local/bin/fdb-ui-entrypoint \
 && mkdir -p /app/defaults /app/data/logs /app/data/outbox \
 && mv /app/learned.json /app/defaults/learned.json \
 && cp /app/defaults/learned.json /app/data/learned.json \
 && ln -s /app/data/learned.json /app/learned.json \
 && chown -R app:app /app/data /app/defaults \
 && chmod 700 /app/data /app/data/logs /app/data/outbox \
 && chmod 600 /app/data/learned.json

USER app
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=2)"

ENTRYPOINT ["/usr/local/bin/fdb-ui-entrypoint"]
CMD ["python", "-m", "fdb_web"]
