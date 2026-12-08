FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --create-home --uid 1000 app \
    && mkdir -p /data/blobs \
    && chown app:app /data/blobs
USER app

EXPOSE 8000
CMD ["uvicorn", "mca_intake.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
