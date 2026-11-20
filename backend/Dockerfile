FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --create-home --uid 10001 app && mkdir -p /data/uploads && chown -R app:app /data
COPY --chown=app:app app ./app
COPY --chown=app:app tests ./tests
COPY --chown=app:app pytest.ini .

USER app
EXPOSE 8000
# Proxy headers are handled by the app (TRUSTED_PROXIES), not uvicorn.
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-server-header"]
