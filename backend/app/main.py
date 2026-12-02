"""FastAPI application: REST APIs, SSE token streaming, and SPA static mount."""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import config, database, ingest
from app.graph.workflow import rag_graph
from app.llm_factory import build_llm

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize data directories and SQLite schema on startup."""
    config.ensure_data_dirs()
    await database.init_db()
    yield


app = FastAPI(title="BYOK Manual RAG", lifespan=lifespan)


# --- Request / Response schemas ---


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)


class ChatStreamRequest(BaseModel):
    message: str = Field(..., min_length=1)
    selected_filenames: list[str] | None = None


# --- Streaming <think>...</think> stripper ---


class ThinkTagFilter:
    """Stateful streaming filter that removes <think>...</think> spans across chunk boundaries."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._buffer = ""
        self._in_think = False

    @staticmethod
    def _partial_suffix_len(text: str, tag: str) -> int:
        max_len = min(len(text), len(tag) - 1)
        lower_text = text.lower()
        for length in range(max_len, 0, -1):
            if tag.startswith(lower_text[-length:]):
                return length
        return 0

    def feed(self, chunk: str) -> str:
        """Consume a streamed text chunk and return sanitized output text."""
        if not chunk:
            return ""
        self._buffer += chunk
        output: list[str] = []

        while self._buffer:
            lower = self._buffer.lower()
            if self._in_think:
                close_idx = lower.find(self._CLOSE)
                if close_idx != -1:
                    self._buffer = self._buffer[close_idx + len(self._CLOSE) :]
                    self._in_think = False
                    continue
                hold = self._partial_suffix_len(self._buffer, self._CLOSE)
                self._buffer = self._buffer[-hold:] if hold else ""
                break
            else:
                open_idx = lower.find(self._OPEN)
                if open_idx != -1:
                    if open_idx > 0:
                        output.append(self._buffer[:open_idx])
                    self._buffer = self._buffer[open_idx + len(self._OPEN) :]
                    self._in_think = True
                    continue
                hold = self._partial_suffix_len(self._buffer, self._OPEN)
                emit_upto = len(self._buffer) - hold
                if emit_upto > 0:
                    output.append(self._buffer[:emit_upto])
                    self._buffer = self._buffer[emit_upto:]
                break

        return "".join(output)

    def flush(self) -> str:
        """Flush remaining buffered text at the end of the stream."""
        if self._in_think:
            self._buffer = ""
            return ""
        rem = self._buffer
        self._buffer = ""
        return rem


def _sse_line(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _extract_chunk_text(chunk: Any) -> str:
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "".join(parts)
    return ""


def _safe_error_message(exc: Exception) -> str:
    msg = str(exc).strip()
    if not msg:
        return exc.__class__.__name__
    return msg[:500]


# --- API Routes ---


@app.get("/api/health")
async def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/api/projects")
async def get_projects() -> dict[str, list[dict[str, Any]]]:
    projects = await database.list_projects()
    return {"projects": projects}


@app.post("/api/projects", status_code=201)
async def create_project(body: CreateProjectRequest) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Project name cannot be empty.")
    description = body.description.strip() if body.description else None
    project = await database.create_project(name=name, description=description)
    return {"project": project}


@app.delete("/api/projects/{project_id}")
async def remove_project(project_id: str) -> dict[str, bool]:
    project = await database.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    await ingest.delete_project_assets(project_id)
    await database.delete_project(project_id)
    return {"ok": True}


@app.get("/api/projects/{project_id}/documents")
async def get_documents(project_id: str) -> dict[str, list[dict[str, Any]]]:
    if await database.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    docs = await database.list_documents(project_id)
    return {"documents": docs}


@app.post("/api/projects/{project_id}/documents", status_code=202)
async def upload_documents(
    project_id: str,
    files: list[UploadFile] = File(...),
) -> dict[str, list[dict[str, Any]]]:
    if await database.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if not files:
        raise HTTPException(status_code=400, detail="No files provided.")

    results: list[dict[str, Any]] = []
    for upload in files:
        raw_name = upload.filename or "unnamed"
        safe_filename = Path(raw_name).name or "unnamed"
        doc_id = str(uuid.uuid4())
        dest_path = ingest.get_upload_path(project_id, doc_id, safe_filename)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        content = await upload.read()
        dest_path.write_bytes(content)

        doc_row = await database.create_document(
            project_id=project_id,
            filename=safe_filename,
            doc_id=doc_id,
        )
        ingest.schedule_document_indexing(
            project_id=project_id,
            doc_id=doc_id,
            filename=safe_filename,
            file_path=dest_path,
        )
        results.append(
            {
                "id": doc_row["id"],
                "document_id": doc_row["id"],
                "filename": doc_row["filename"],
                "status": doc_row["status"],
                "chunk_count": doc_row["chunk_count"],
                "error": doc_row["error"],
                "uploaded_at": doc_row["uploaded_at"],
            }
        )

    return {"documents": results}


@app.delete("/api/projects/{project_id}/documents/{doc_id}")
async def remove_document(project_id: str, doc_id: str) -> dict[str, bool]:
    doc = await database.get_document(project_id, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    await ingest.delete_document_assets(project_id, doc_id, doc["filename"])
    return {"ok": True}


@app.get("/api/projects/{project_id}/messages")
async def get_messages(
    project_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    before: str | None = Query(default=None),
) -> dict[str, list[dict[str, Any]]]:
    if await database.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    messages = await database.list_messages(project_id=project_id, limit=limit, before=before)
    return {"messages": messages}


@app.delete("/api/projects/{project_id}/messages")
async def delete_messages(project_id: str) -> dict[str, int]:
    if await database.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    deleted = await database.clear_messages(project_id)
    return {"deleted": deleted}


@app.post("/api/projects/{project_id}/chat/stream")
async def chat_stream(
    project_id: str,
    body: ChatStreamRequest,
    x_api_key: str = Header(default="", alias="X-API-Key"),
    x_base_url: str | None = Header(default=None, alias="X-Base-URL"),
    x_model_name: str = Header(default="", alias="X-Model-Name"),
) -> StreamingResponse:
    if await database.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")

    user_text = body.message.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    api_key = x_api_key.strip()
    base_url = x_base_url.strip() if x_base_url else None
    model_name = x_model_name.strip() or "gpt-4o-mini"
    selected_filenames = body.selected_filenames

    async def event_generator() -> AsyncIterator[str]:
        # 1. Persist user message immediately and emit its ID.
        user_msg = await database.insert_message(
            project_id=project_id,
            role="user",
            content=user_text,
        )
        yield _sse_line({"type": "meta", "user_message_id": user_msg["id"]})

        if not api_key:
            yield _sse_line({"type": "error", "message": "Missing X-API-Key header."})
            return

        # 2. Initial status event.
        yield _sse_line(
            {"type": "status", "message": "Searching & reranking project manuals..."}
        )

        # 3. Load last 8 prior messages excluding the newly inserted user message.
        history = await database.load_recent_history(
            project_id=project_id,
            exclude_message_id=user_msg["id"],
            limit=config.MAX_HISTORY_MESSAGES,
        )

        llm = build_llm(api_key=api_key, base_url=base_url, model=model_name)
        inputs = {
            "project_id": project_id,
            "query": user_text,
            "selected_filenames": selected_filenames,
            "history": history,
            "parents": [],
            "relevant": False,
            "retry_count": 0,
            "rewritten_query": None,
        }

        think_filter = ThinkTagFilter()
        assistant_tokens: list[str] = []
        latest_parents: list[dict[str, Any]] = []
        final_sources: list[dict[str, Any]] = []
        sources_emitted = False

        try:
            async for ev in rag_graph.astream_events(
                inputs,
                config={"configurable": {"llm": llm}},
                version="v2",
            ):
                ev_type = ev.get("event")
                ev_name = ev.get("name")
                metadata = ev.get("metadata") or {}
                node_name = metadata.get("langgraph_node")

                if ev_type == "on_chain_end" and ev_name in {"retrieve", "grade_documents"}:
                    node_output = (ev.get("data") or {}).get("output")
                    if isinstance(node_output, dict) and "parents" in node_output:
                        latest_parents = node_output.get("parents") or []
                elif ev_type == "on_chain_start" and ev_name == "rewrite_query":
                    yield _sse_line(
                        {"type": "status", "message": "Rewriting technical query..."}
                    )
                elif ev_type == "on_chain_start" and ev_name == "generate" and not sources_emitted:
                    node_input = (ev.get("data") or {}).get("input")
                    parents = (
                        node_input.get("parents")
                        if isinstance(node_input, dict) and "parents" in node_input
                        else latest_parents
                    ) or []
                    final_sources = [
                        {
                            "source": p["source"],
                            "page": p["page"],
                            "snippet": p["snippet"],
                            "parent_id": p["parent_id"],
                        }
                        for p in parents
                    ]
                    sources_emitted = True
                    yield _sse_line({"type": "sources", "sources": final_sources})
                elif ev_type == "on_chat_model_stream" and node_name == "generate":
                    raw_delta = _extract_chunk_text((ev.get("data") or {}).get("chunk"))
                    if raw_delta:
                        clean_delta = think_filter.feed(raw_delta)
                        if clean_delta:
                            assistant_tokens.append(clean_delta)
                            yield _sse_line({"type": "token", "content": clean_delta})

            trailing = think_filter.flush()
            if trailing:
                assistant_tokens.append(trailing)
                yield _sse_line({"type": "token", "content": trailing})

            assistant_content = "".join(assistant_tokens).strip()
            assistant_msg = await database.insert_message(
                project_id=project_id,
                role="assistant",
                content=assistant_content,
                sources=final_sources,
                model=model_name,
            )
            yield _sse_line(
                {
                    "type": "meta",
                    "assistant_message_id": assistant_msg["id"],
                    "model": model_name,
                }
            )
            yield _sse_line({"type": "done"})
        except Exception as exc:
            logger.exception("Chat stream failed for project %s", project_id)
            yield _sse_line({"type": "error", "message": _safe_error_message(exc)})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# Mount built frontend SPA static files AFTER all /api/* routes.
_static_dir = config.get_static_dir()
if _static_dir is not None:
    app.mount("/", StaticFiles(directory=str(_static_dir), html=True), name="static")
