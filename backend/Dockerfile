FROM python:3.12.16-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --create-home --uid 10001 app && mkdir -p /data/uploads && chown -R app:app /data
COPY --chown=app:app app ./app
COPY --chown=app:app seed ./seed
COPY --chown=app:app tests ./tests
COPY --chown=app:app pytest.ini .

USER app
EXPOSE 8000
# Proxy headers are handled by the app (TRUSTED_PROXIES), not uvicorn.
# One process on purpose: SQLite, the in-memory rate limiter and the generation queue live in it.
# --limit-concurrency answers 503 instead of piling up when overloaded (live-update streams count, and are cheap); graceful shutdown lets requests finish.
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-server-header",      "--limit-concurrency", "1000", "--timeout-keep-alive", "5", "--timeout-graceful-shutdown", "15"]
