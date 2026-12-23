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
from app.model_catalog import fetch_models

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    config.ensure_data_dirs()
    await database.init_db()
    yield


app = FastAPI(title="BYOK Manual RAG", lifespan=lifespan)


# --- Request / Response schemas ---


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)


PRESET_PATTERN = "^(openrouter|deepseek|openai|custom)$"


class CreateCredentialRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    preset: str = Field(..., pattern=PRESET_PATTERN)
    api_key: str = Field(..., min_length=1, max_length=2000)
    base_url: str | None = Field(default=None, max_length=500)
    model: str = Field(default="", max_length=200)
    is_default: bool = False


class UpdateCredentialRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    preset: str | None = Field(default=None, pattern=PRESET_PATTERN)
    api_key: str | None = Field(default=None, max_length=2000)
    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    is_default: bool | None = None


class ModelPreviewRequest(BaseModel):
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str = Field(..., min_length=1, max_length=2000)


class ChatStreamRequest(BaseModel):
    message: str = Field(..., min_length=1)
    selected_filenames: list[str] | None = None
    credential_id: str | None = None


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


# --- Credentials (provider profiles with encrypted API keys) ---


@app.get("/api/credentials")
async def get_credentials() -> dict[str, list[dict[str, Any]]]:
    return {"credentials": await database.list_credentials()}


@app.post("/api/credentials", status_code=201)
async def create_credentials(body: CreateCredentialRequest) -> dict[str, list[dict[str, Any]]]:
    try:
        await database.create_credential(
            name=body.name.strip(),
            preset=body.preset,
            api_key=body.api_key.strip(),
            base_url=body.base_url.strip() if body.base_url else None,
            model=body.model.strip(),
            is_default=body.is_default,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"credentials": await database.list_credentials()}


@app.put("/api/credentials/{credential_id}")
async def update_credentials(
    credential_id: str, body: UpdateCredentialRequest
) -> dict[str, list[dict[str, Any]]]:
    try:
        updated = await database.update_credential(
            credential_id,
            name=body.name.strip() if body.name else None,
            preset=body.preset,
            api_key=body.api_key.strip() if body.api_key else None,
            base_url=body.base_url.strip() if body.base_url is not None else None,
            model=body.model.strip() if body.model is not None else None,
            is_default=body.is_default,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if updated is None:
        raise HTTPException(status_code=404, detail="Credential not found.")
    return {"credentials": await database.list_credentials()}


@app.delete("/api/credentials/{credential_id}")
async def remove_credentials(credential_id: str) -> dict[str, list[dict[str, Any]]]:
    if not await database.delete_credential(credential_id):
        raise HTTPException(status_code=404, detail="Credential not found.")
    return {"credentials": await database.list_credentials()}


@app.post("/api/credentials/{credential_id}/default")
async def make_default_credential(credential_id: str) -> dict[str, list[dict[str, Any]]]:
    if await database.set_default_credential(credential_id) is None:
        raise HTTPException(status_code=404, detail="Credential not found.")
    return {"credentials": await database.list_credentials()}


@app.get("/api/credentials/{credential_id}/models")
async def get_credential_models(credential_id: str) -> dict[str, list[str]]:
    """List models available to a saved credential (stored key + base URL)."""
    try:
        credential = await database.resolve_credential(credential_id)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    if credential is None:
        raise HTTPException(status_code=404, detail="Credential not found.")
    try:
        models = await fetch_models(credential["base_url"], credential["api_key"])
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"models": models}


@app.post("/api/credentials/models/preview")
async def preview_models(body: ModelPreviewRequest) -> dict[str, list[str]]:
    """List models for an unsaved base URL + API key (form preview)."""
    try:
        models = await fetch_models(body.base_url, body.api_key)
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"models": models}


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

    header_api_key = x_api_key.strip()
    header_base_url = x_base_url.strip() if x_base_url else None
    header_model = x_model_name.strip()
    selected_filenames = body.selected_filenames

    async def event_generator() -> AsyncIterator[str]:
        user_msg = await database.insert_message(
            project_id=project_id,
            role="user",
            content=user_text,
        )
        yield _sse_line({"type": "meta", "user_message_id": user_msg["id"]})

        # X-API-Key header wins, then body.credential_id, then the default profile.
        api_key = header_api_key
        base_url = header_base_url
        model_name = header_model
        if not api_key:
            try:
                credential = await database.resolve_credential(body.credential_id)
            except ValueError as exc:
                yield _sse_line({"type": "error", "message": str(exc)})
                return
            if credential is None:
                message = (
                    "Saved credential not found."
                    if body.credential_id
                    else "No credential configured. Save one in the sidebar settings."
                )
                yield _sse_line({"type": "error", "message": message})
                return
            api_key = credential["api_key"]
            base_url = base_url or credential["base_url"]
            model_name = model_name or credential["model"]
        model_name = model_name or "gpt-4o-mini"

        yield _sse_line(
            {"type": "status", "message": "Searching & reranking project manuals..."}
        )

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
