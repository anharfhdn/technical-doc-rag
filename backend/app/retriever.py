"""Hybrid dense + BM25 retrieval, Flashrank multilingual reranking, and parent expansion."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from flashrank import Ranker
from langchain.retrievers import EnsembleRetriever
from langchain_community.document_compressors.flashrank_rerank import FlashrankRerank
from langchain_community.retrievers import BM25Retriever
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from app import database
from app.config import (
    BM25_K,
    CHROMA_COLLECTION,
    DENSE_K,
    FLASHRANK_CACHE_PATH,
    MAX_PARENTS,
    RERANK_MODEL,
    SNIPPET_MAX_CHARS,
)
from app.ingest import get_chroma_client, get_vectorstore, register_index_change_callback

# Cache BM25 retriever per project_id keyed by (ready_doc_count, max_uploaded_at).
_bm25_cache: dict[str, tuple[tuple[int, str | None], BM25Retriever | None]] = {}
_reranker: FlashrankRerank | None = None
_reranker_lock = threading.Lock()


def invalidate_bm25_cache(project_id: str) -> None:
    """Drop cached BM25 index for a project."""
    _bm25_cache.pop(project_id, None)


register_index_change_callback(invalidate_bm25_cache)


def get_reranker() -> FlashrankRerank:
    """Return singleton multilingual FlashrankRerank bound to FLASHRANK_CACHE_PATH."""
    global _reranker
    if _reranker is None:
        with _reranker_lock:
            if _reranker is None:
                ranker_client = Ranker(model_name=RERANK_MODEL, cache_dir=FLASHRANK_CACHE_PATH)
                _reranker = FlashrankRerank(
                    client=ranker_client,
                    model=RERANK_MODEL,
                    top_n=20,
                )
    return _reranker


class FilteredBM25Retriever(BaseRetriever):
    """Wraps a project-wide BM25Retriever and filters hits by selected_filenames after ranking."""

    base_retriever: BM25Retriever
    selected_filenames: list[str] | None = None

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun,
    ) -> list[Document]:
        hits = self.base_retriever.invoke(query)
        if self.selected_filenames:
            allowed = set(self.selected_filenames)
            hits = [doc for doc in hits if doc.metadata.get("source") in allowed]
        return hits


def _get_or_build_bm25_sync(
    project_id: str,
    signature: tuple[int, str | None],
) -> BM25Retriever | None:
    """Return cached project BM25Retriever or rebuild from Chroma child chunks."""
    cached = _bm25_cache.get(project_id)
    if cached is not None and cached[0] == signature:
        return cached[1]

    collection = get_chroma_client().get_or_create_collection(CHROMA_COLLECTION)
    result = collection.get(
        where={"project_id": project_id},
        include=["documents", "metadatas"],
    )
    raw_ids = result.get("ids") or []
    raw_docs = result.get("documents") or []
    raw_metas = result.get("metadatas") or []

    docs: list[Document] = []
    for cid, text, meta in zip(raw_ids, raw_docs, raw_metas):
        if not text:
            continue
        merged_meta = dict(meta or {})
        merged_meta.setdefault("child_id", cid)
        docs.append(Document(page_content=text, metadata=merged_meta))

    if not docs:
        _bm25_cache[project_id] = (signature, None)
        return None

    retriever = BM25Retriever.from_documents(docs, k=BM25_K)
    _bm25_cache[project_id] = (signature, retriever)
    return retriever


def _child_key(doc: Document) -> str:
    """Stable identifier for deduplicating child documents."""
    return str(
        doc.metadata.get("child_id")
        or doc.id
        or f"{doc.metadata.get('parent_id', '')}:{hash(doc.page_content)}"
    )


def _hybrid_search_and_rerank_sync(
    project_id: str,
    query: str,
    selected_filenames: list[str] | None,
    signature: tuple[int, str | None],
) -> list[Document]:
    """Execute dense + BM25 ensemble retrieval and multilingual Flashrank reranking."""
    bm25_base = _get_or_build_bm25_sync(project_id, signature)
    if bm25_base is None:
        return []

    if selected_filenames:
        where_filter: dict[str, Any] = {
            "$and": [
                {"project_id": project_id},
                {"source": {"$in": selected_filenames}},
            ]
        }
    else:
        where_filter = {"project_id": project_id}

    vectorstore = get_vectorstore()
    dense_retriever = vectorstore.as_retriever(
        search_kwargs={"k": DENSE_K, "filter": where_filter}
    )
    bm25_retriever = FilteredBM25Retriever(
        base_retriever=bm25_base,
        selected_filenames=selected_filenames if selected_filenames else None,
    )

    ensemble = EnsembleRetriever(
        retrievers=[dense_retriever, bm25_retriever],
        weights=[0.5, 0.5],
    )
    candidate_docs = ensemble.invoke(query)
    if not candidate_docs:
        return []

    # Deduplicate by child id while preserving ensemble rank order.
    deduped: list[Document] = []
    seen_child_ids: set[str] = set()
    for doc in candidate_docs:
        key = _child_key(doc)
        if key not in seen_child_ids:
            seen_child_ids.add(key)
            deduped.append(doc)

    if not deduped:
        return []

    reranker = get_reranker()
    reranked = list(reranker.compress_documents(deduped, query))
    return reranked


async def retrieve_parent_context(
    project_id: str,
    query: str,
    selected_filenames: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Retrieve, rerank, and expand up to 4 unique parent chunks for a project query."""
    if selected_filenames is not None and len(selected_filenames) == 0:
        return []

    signature = await database.get_ready_documents_signature(project_id)
    if signature[0] == 0:
        return []

    reranked_children = await asyncio.to_thread(
        _hybrid_search_and_rerank_sync,
        project_id,
        query,
        selected_filenames,
        signature,
    )
    if not reranked_children:
        return []

    ordered_parent_ids: list[str] = []
    snippets_by_parent: dict[str, str] = {}
    for child in reranked_children:
        parent_id = child.metadata.get("parent_id")
        if not parent_id or parent_id in snippets_by_parent:
            continue
        snippets_by_parent[parent_id] = child.page_content[:SNIPPET_MAX_CHARS].strip()
        ordered_parent_ids.append(parent_id)
        if len(ordered_parent_ids) >= MAX_PARENTS:
            break

    if not ordered_parent_ids:
        return []

    parents_by_id = await database.get_parent_chunks_by_ids(ordered_parent_ids)
    results: list[dict[str, Any]] = []
    for parent_id in ordered_parent_ids:
        row = parents_by_id.get(parent_id)
        if row is None:
            continue
        results.append(
            {
                "parent_id": row["id"],
                "source": row["source"],
                "page": row["page"],
                "content": row["content"],
                "snippet": snippets_by_parent.get(parent_id, ""),
            }
        )
    return results
