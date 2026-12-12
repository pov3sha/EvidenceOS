FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OLLAMA_NO_CLOUD=1

RUN groupadd -r evidence && useradd -r -g evidence -d /app -s /sbin/nologin evidence \
    && mkdir -p /app /data/uploads \
    && chown -R evidence:evidence /app /data

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
COPY alembic.ini ./
COPY alembic ./alembic

RUN pip install --no-cache-dir . \
    && chown -R evidence:evidence /app /data

USER evidence
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

