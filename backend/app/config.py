"""Application configuration and model cache path wiring."""

import os
from pathlib import Path

# Cache paths MUST live outside /app/data so runtime bind mounts cannot shadow them.
CACHE_BASE = os.environ.get("MODEL_CACHE_DIR", "/app/model_cache")
os.environ.setdefault("FASTEMBED_CACHE_PATH", f"{CACHE_BASE}/fastembed")
os.environ.setdefault("HF_HOME", f"{CACHE_BASE}/hf")
os.environ.setdefault("FLASHRANK_CACHE_PATH", f"{CACHE_BASE}/flashrank")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

for _p in (
    os.environ["FASTEMBED_CACHE_PATH"],
    os.environ["HF_HOME"],
    os.environ["FLASHRANK_CACHE_PATH"],
):
    os.makedirs(_p, exist_ok=True)

FASTEMBED_CACHE_PATH = os.environ["FASTEMBED_CACHE_PATH"]
HF_HOME = os.environ["HF_HOME"]
FLASHRANK_CACHE_PATH = os.environ["FLASHRANK_CACHE_PATH"]

BACKEND_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BACKEND_DIR / "data")))
UPLOADS_DIR = DATA_DIR / "uploads"
VECTORDB_DIR = DATA_DIR / "vectordb"
DB_PATH = DATA_DIR / "app.db"

EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
RERANK_MODEL = "ms-marco-MultiBERT-L-12"
CHROMA_COLLECTION = "manuals"

PARENT_CHUNK_SIZE = 1500
PARENT_CHUNK_OVERLAP = 200
CHILD_CHUNK_SIZE = 350
CHILD_CHUNK_OVERLAP = 50
SCANNED_PDF_MIN_CHARS_PER_PAGE = 40

DENSE_K = 15
BM25_K = 15
MAX_PARENTS = 4
SNIPPET_MAX_CHARS = 200
MAX_HISTORY_MESSAGES = 8
MAX_RETRIES = 2


def ensure_data_dirs() -> None:
    """Create persistent data subdirectories if they do not exist."""
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    VECTORDB_DIR.mkdir(parents=True, exist_ok=True)


def get_static_dir() -> Path | None:
    """Return the built frontend static directory if present."""
    container_static = BACKEND_DIR / "static"
    if container_static.is_dir():
        return container_static
    local_dist = BACKEND_DIR.parent / "frontend" / "dist"
    if local_dist.is_dir():
        return local_dist
    return None
