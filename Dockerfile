# Stage 1 — frontend
FROM oven/bun:1-alpine AS fe
WORKDIR /fe
COPY frontend/package.json frontend/bun.lock* ./
RUN bun install --frozen-lockfile || bun install
COPY frontend/ ./
RUN bun run build

# Stage 2 — backend + static UI
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MODEL_CACHE_DIR=/app/model_cache \
    FASTEMBED_CACHE_PATH=/app/model_cache/fastembed \
    HF_HOME=/app/model_cache/hf \
    FLASHRANK_CACHE_PATH=/app/model_cache/flashrank

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential curl && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Pre-download models into /app/model_cache — OUTSIDE the /app/data bind mount
RUN mkdir -p /app/model_cache/fastembed /app/model_cache/hf /app/model_cache/flashrank && python - <<'PY'
import os
from fastembed import TextEmbedding
from fastembed.common.model_description import ModelSource, PoolingType
from flashrank import Ranker
from langchain_community.document_compressors.flashrank_rerank import FlashrankRerank
from langchain_community.embeddings import FastEmbedEmbeddings

TextEmbedding.add_custom_model(
    model="intfloat/multilingual-e5-small",
    pooling=PoolingType.MEAN,
    normalization=True,
    sources=ModelSource(hf="intfloat/multilingual-e5-small"),
    dim=384,
    model_file="onnx/model.onnx",
)
FastEmbedEmbeddings(
    model_name="intfloat/multilingual-e5-small",
    cache_dir=os.environ["FASTEMBED_CACHE_PATH"],
)
ranker = Ranker(
    model_name="ms-marco-MultiBERT-L-12",
    cache_dir=os.environ["FLASHRANK_CACHE_PATH"],
)
FlashrankRerank(client=ranker, model="ms-marco-MultiBERT-L-12")
print("model caches warmed at /app/model_cache")
PY

COPY backend/app/ ./app/
COPY --from=fe /fe/dist/ ./static/
RUN mkdir -p /app/data/uploads /app/data/vectordb

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
