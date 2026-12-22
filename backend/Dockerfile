FROM python:3.12-slim

ARG INSTALL_PARSER=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/var/cache/docling/hf

WORKDIR /app

COPY requirements.txt requirements-parser.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

RUN if [ "$INSTALL_PARSER" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
        poppler-utils \
        tesseract-ocr \
        tesseract-ocr-eng \
      && rm -rf /var/lib/apt/lists/* \
      && pip install -r requirements-parser.txt; \
    fi

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /var/cache/docling/hf \
    && chown -R appuser:appuser /app /var/cache/docling
USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
