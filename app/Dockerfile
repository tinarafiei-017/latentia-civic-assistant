# Built ON the Spark (linux/arm64): git clone, then `docker compose up --build`.
# No model weights are baked in: LLM/embeddings are reached by URL, OCR models by a mounted folder.
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
# libgl1 / libglib2.0-0: needed by opencv (a dependency of RapidOCR)
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
ENV DATA_DIR=/data OCR_MODEL_DIR=/models
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s \
  CMD curl -fsS http://localhost:8080/health || exit 1
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
