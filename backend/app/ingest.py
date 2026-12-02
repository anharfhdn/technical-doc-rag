"""Table-aware document parsing, parent-child chunking, and async indexing."""

from __future__ import annotations

import asyncio
import logging
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings
import pymupdf4llm
from fastembed import TextEmbedding
from fastembed.common.model_description import ModelSource, PoolingType
from langchain_chroma import Chroma
from langchain_community.embeddings import FastEmbedEmbeddings
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app import database
from app.config import (
    CHILD_CHUNK_OVERLAP,
    CHILD_CHUNK_SIZE,
    CHROMA_COLLECTION,
    EMBEDDING_MODEL,
    FASTEMBED_CACHE_PATH,
    PARENT_CHUNK_OVERLAP,
    PARENT_CHUNK_SIZE,
    SCANNED_PDF_MIN_CHARS_PER_PAGE,
    UPLOADS_DIR,
    VECTORDB_DIR,
    ensure_data_dirs,
)

logger = logging.getLogger(__name__)

_embeddings: "E5FastEmbedEmbeddings | None" = None
_chroma_client: chromadb.PersistentClient | None = None
_init_lock = threading.RLock()
_chroma_write_lock = threading.Lock()
_background_tasks: set[asyncio.Task[Any]] = set()

# Callback set by retriever to avoid circular imports while invalidating BM25 cache.
_on_index_change_callback: Any = None


def register_index_change_callback(cb: Any) -> None:
    """Register a callback invoked with project_id whenever indexed docs change."""
    global _on_index_change_callback
    _on_index_change_callback = cb


def _notify_index_change(project_id: str) -> None:
    if _on_index_change_callback is not None:
        _on_index_change_callback(project_id)


class ScannedPdfError(Exception):
    """Raised when a PDF contains insufficient extractable text (scanned/image-only)."""


class E5FastEmbedEmbeddings(FastEmbedEmbeddings):
    """FastEmbed wrapper applying E5 passage/query prefixes during embedding only."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return super().embed_documents([f"passage: {text}" for text in texts])

    def embed_query(self, text: str) -> list[float]:
        return super().embed_query(f"query: {text}")


def ensure_e5_small_registered() -> None:
    """Register intfloat/multilingual-e5-small in FastEmbed if not already registered."""
    existing = {m["model"].lower() for m in TextEmbedding.list_supported_models()}
    if EMBEDDING_MODEL.lower() not in existing:
        TextEmbedding.add_custom_model(
            model=EMBEDDING_MODEL,
            pooling=PoolingType.MEAN,
            normalization=True,
            sources=ModelSource(hf=EMBEDDING_MODEL),
            dim=384,
            model_file="onnx/model.onnx",
        )


def get_embeddings() -> E5FastEmbedEmbeddings:
    """Return the singleton E5 FastEmbed embedding instance."""
    global _embeddings
    if _embeddings is None:
        with _init_lock:
            if _embeddings is None:
                ensure_e5_small_registered()
                _embeddings = E5FastEmbedEmbeddings(
                    model_name=EMBEDDING_MODEL,
                    cache_dir=FASTEMBED_CACHE_PATH,
                )
    return _embeddings


def get_chroma_client() -> chromadb.PersistentClient:
    """Return the singleton PersistentClient for ChromaDB."""
    global _chroma_client
    if _chroma_client is None:
        with _init_lock:
            if _chroma_client is None:
                ensure_data_dirs()
                client = chromadb.PersistentClient(
                    path=str(VECTORDB_DIR),
                    settings=ChromaSettings(anonymized_telemetry=False),
                )
                client.get_or_create_collection(CHROMA_COLLECTION)
                _chroma_client = client
    return _chroma_client


def get_vectorstore() -> Chroma:
    """Return the LangChain Chroma vectorstore bound to the manuals collection."""
    with _init_lock:
        return Chroma(
            client=get_chroma_client(),
            collection_name=CHROMA_COLLECTION,
            embedding_function=get_embeddings(),
        )


def get_upload_path(project_id: str, doc_id: str, filename: str) -> Path:
    """Return the disk path for an uploaded document."""
    safe_name = Path(filename).name
    return UPLOADS_DIR / project_id / f"{doc_id}__{safe_name}"


def _parse_pdf_sync(file_path: Path) -> list[dict[str, Any]]:
    """Extract table-aware Markdown pages from a PDF file."""
    page_chunks = pymupdf4llm.to_markdown(str(file_path), page_chunks=True)
    if not page_chunks:
        raise ScannedPdfError(
            "No extractable text — this PDF appears to be scanned. OCR is not supported in this build."
        )

    pages: list[dict[str, Any]] = []
    total_chars = 0
    for idx, chunk in enumerate(page_chunks):
        text = chunk.get("text") or ""
        total_chars += len(text.strip())
        meta = chunk.get("metadata") or {}
        raw_page = meta.get("page")
        page_num = int(raw_page) if isinstance(raw_page, int) and raw_page >= 1 else idx + 1
        pages.append({"page": page_num, "text": text})

    if total_chars == 0 or (total_chars / len(pages)) < SCANNED_PDF_MIN_CHARS_PER_PAGE:
        raise ScannedPdfError(
            "No extractable text — this PDF appears to be scanned. OCR is not supported in this build."
        )
    return pages


def _parse_markdown_sync(file_path: Path) -> list[dict[str, Any]]:
    """Read a Markdown file as a single page."""
    text = file_path.read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        raise ValueError("Markdown file contains no extractable text.")
    return [{"page": 1, "text": text}]


def _split_and_embed_sync(
    project_id: str,
    doc_id: str,
    filename: str,
    file_path: Path,
) -> tuple[list[dict[str, Any]], int]:
    """Parse file, create parent/child chunks, and push children to Chroma."""
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        pages = _parse_pdf_sync(file_path)
    elif suffix in {".md", ".markdown"}:
        pages = _parse_markdown_sync(file_path)
    else:
        raise ValueError(f"Unsupported file extension '{suffix}'. Only .pdf and .md are supported.")

    parent_splitter = RecursiveCharacterTextSplitter(
        chunk_size=PARENT_CHUNK_SIZE,
        chunk_overlap=PARENT_CHUNK_OVERLAP,
    )
    child_splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHILD_CHUNK_SIZE,
        chunk_overlap=CHILD_CHUNK_OVERLAP,
    )

    parent_records: list[dict[str, Any]] = []
    child_docs: list[Document] = []
    child_ids: list[str] = []

    for page_info in pages:
        page_num = page_info["page"]
        page_text = page_info["text"]
        if not page_text.strip():
            continue

        for parent_text in parent_splitter.split_text(page_text):
            if not parent_text.strip():
                continue
            parent_id = str(uuid.uuid4())
            parent_records.append(
                {
                    "id": parent_id,
                    "project_id": project_id,
                    "document_id": doc_id,
                    "source": filename,
                    "page": page_num,
                    "content": parent_text,
                }
            )
            for child_text in child_splitter.split_text(parent_text):
                if not child_text.strip():
                    continue
                child_id = str(uuid.uuid4())
                child_ids.append(child_id)
                child_docs.append(
                    Document(
                        page_content=child_text,
                        metadata={
                            "project_id": project_id,
                            "document_id": doc_id,
                            "parent_id": parent_id,
                            "child_id": child_id,
                            "source": filename,
                            "page": page_num,
                        },
                    )
                )

    if not child_docs:
        raise ValueError("No text chunks could be extracted from the document.")

    vectorstore = get_vectorstore()
    batch_size = 100
    with _chroma_write_lock:
        for i in range(0, len(child_docs), batch_size):
            vectorstore.add_documents(
                documents=child_docs[i : i + batch_size],
                ids=child_ids[i : i + batch_size],
            )

    return parent_records, len(child_docs)


async def process_document_task(
    project_id: str,
    doc_id: str,
    filename: str,
    file_path: Path,
) -> None:
    """Background coroutine to parse, split, embed, and mark a document ready or failed."""
    try:
        parent_records, child_count = await asyncio.to_thread(
            _split_and_embed_sync,
            project_id,
            doc_id,
            filename,
            file_path,
        )
        # Verify the document was not deleted while indexing.
        existing = await database.get_document(project_id, doc_id)
        if existing is None:
            await asyncio.to_thread(_delete_chroma_by_document_sync, doc_id)
            return

        await database.insert_parent_chunks(parent_records)
        await database.update_document_status(
            doc_id=doc_id,
            status="ready",
            chunk_count=child_count,
            error=None,
        )
        _notify_index_change(project_id)
    except ScannedPdfError as exc:
        logger.warning("Scanned PDF rejected for document %s: %s", doc_id, exc)
        await database.update_document_status(
            doc_id=doc_id,
            status="failed",
            chunk_count=0,
            error=str(exc),
        )
    except Exception as exc:
        logger.exception("Failed indexing document %s (%s)", doc_id, filename)
        await database.update_document_status(
            doc_id=doc_id,
            status="failed",
            chunk_count=0,
            error=str(exc),
        )


def schedule_document_indexing(
    project_id: str,
    doc_id: str,
    filename: str,
    file_path: Path,
) -> None:
    """Schedule background document indexing and hold a strong task reference."""
    task = asyncio.create_task(
        process_document_task(project_id, doc_id, filename, file_path)
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _delete_chroma_by_document_sync(doc_id: str) -> None:
    with _chroma_write_lock:
        collection = get_chroma_client().get_or_create_collection(CHROMA_COLLECTION)
        collection.delete(where={"document_id": doc_id})


def _delete_chroma_by_project_sync(project_id: str) -> None:
    with _chroma_write_lock:
        collection = get_chroma_client().get_or_create_collection(CHROMA_COLLECTION)
        collection.delete(where={"project_id": project_id})


async def delete_document_assets(project_id: str, doc_id: str, filename: str) -> None:
    """Remove Chroma vectors, physical upload file, SQLite rows, and BM25 cache for a doc."""
    await asyncio.to_thread(_delete_chroma_by_document_sync, doc_id)

    upload_path = get_upload_path(project_id, doc_id, filename)
    if upload_path.exists():
        upload_path.unlink()
    else:
        project_dir = UPLOADS_DIR / project_id
        if project_dir.is_dir():
            for match in project_dir.glob(f"{doc_id}__*"):
                match.unlink(missing_ok=True)

    await database.delete_document(project_id, doc_id)
    _notify_index_change(project_id)


async def delete_project_assets(project_id: str) -> None:
    """Remove all Chroma vectors, uploaded files, and BM25 cache for a project."""
    await asyncio.to_thread(_delete_chroma_by_project_sync, project_id)
    project_dir = UPLOADS_DIR / project_id
    if project_dir.exists():
        await asyncio.to_thread(shutil.rmtree, project_dir, True)
    _notify_index_change(project_id)
