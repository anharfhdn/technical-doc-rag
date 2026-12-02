"""Async SQLite persistence layer using aiosqlite."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import aiosqlite

from app.config import DB_PATH, ensure_data_dirs


def utc_now_iso() -> str:
    """Return a UTC ISO-8601 timestamp with microsecond precision."""
    return datetime.now(timezone.utc).isoformat()


@asynccontextmanager
async def get_db() -> AsyncIterator[aiosqlite.Connection]:
    """Yield an aiosqlite connection with foreign keys enabled."""
    ensure_data_dirs()
    conn = await aiosqlite.connect(str(DB_PATH))
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        await conn.close()


async def init_db() -> None:
    """Initialize SQLite schema and indexes."""
    async with get_db() as db:
        await db.execute("PRAGMA journal_mode = WAL;")
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL CHECK(status IN ('indexing','ready','failed')),
                error TEXT,
                uploaded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS parent_chunks (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                source TEXT NOT NULL,
                page INTEGER NOT NULL,
                content TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                content TEXT NOT NULL,
                sources_json TEXT,
                model TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_parent_chunks_document_id
                ON parent_chunks(document_id);

            CREATE INDEX IF NOT EXISTS idx_messages_project_created
                ON messages(project_id, created_at);
            """
        )
        await db.commit()


# --- Projects ---


async def list_projects() -> list[dict[str, Any]]:
    """Return all projects ordered by creation time ascending."""
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id, name, description, created_at FROM projects ORDER BY created_at ASC"
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_project(project_id: str) -> dict[str, Any] | None:
    """Return a single project by ID, or None if missing."""
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id, name, description, created_at FROM projects WHERE id = ?",
            (project_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_project(name: str, description: str | None = None) -> dict[str, Any]:
    """Create and return a new project row."""
    project = {
        "id": str(uuid.uuid4()),
        "name": name,
        "description": description,
        "created_at": utc_now_iso(),
    }
    async with get_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, ?)",
            (project["id"], project["name"], project["description"], project["created_at"]),
        )
        await db.commit()
    return project


async def delete_project(project_id: str) -> bool:
    """Delete a project row (cascades documents, parent_chunks, messages)."""
    async with get_db() as db:
        cursor = await db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        await db.commit()
        return cursor.rowcount > 0


# --- Documents ---


async def list_documents(project_id: str) -> list[dict[str, Any]]:
    """Return all documents for a project ordered by upload time ascending."""
    async with get_db() as db:
        cursor = await db.execute(
            """
            SELECT id, project_id, filename, chunk_count, status, error, uploaded_at
            FROM documents
            WHERE project_id = ?
            ORDER BY uploaded_at ASC, rowid ASC
            """,
            (project_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_document(project_id: str, doc_id: str) -> dict[str, Any] | None:
    """Return a single document scoped to project_id."""
    async with get_db() as db:
        cursor = await db.execute(
            """
            SELECT id, project_id, filename, chunk_count, status, error, uploaded_at
            FROM documents
            WHERE id = ? AND project_id = ?
            """,
            (doc_id, project_id),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_document(project_id: str, filename: str, doc_id: str | None = None) -> dict[str, Any]:
    """Insert a new document row with status='indexing'."""
    document = {
        "id": doc_id or str(uuid.uuid4()),
        "project_id": project_id,
        "filename": filename,
        "chunk_count": 0,
        "status": "indexing",
        "error": None,
        "uploaded_at": utc_now_iso(),
    }
    async with get_db() as db:
        await db.execute(
            """
            INSERT INTO documents (id, project_id, filename, chunk_count, status, error, uploaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                document["id"],
                document["project_id"],
                document["filename"],
                document["chunk_count"],
                document["status"],
                document["error"],
                document["uploaded_at"],
            ),
        )
        await db.commit()
    return document


async def update_document_status(
    doc_id: str,
    status: str,
    chunk_count: int = 0,
    error: str | None = None,
) -> None:
    """Update document status, chunk_count, and optional error message."""
    async with get_db() as db:
        await db.execute(
            "UPDATE documents SET status = ?, chunk_count = ?, error = ? WHERE id = ?",
            (status, chunk_count, error, doc_id),
        )
        await db.commit()


async def delete_document(project_id: str, doc_id: str) -> bool:
    """Delete a document row (cascades parent_chunks)."""
    async with get_db() as db:
        cursor = await db.execute(
            "DELETE FROM documents WHERE id = ? AND project_id = ?",
            (doc_id, project_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_ready_documents_signature(project_id: str) -> tuple[int, str | None]:
    """Return (count, max(uploaded_at)) for ready documents in a project."""
    async with get_db() as db:
        cursor = await db.execute(
            """
            SELECT COUNT(*) AS cnt, MAX(uploaded_at) AS max_ts
            FROM documents
            WHERE project_id = ? AND status = 'ready'
            """,
            (project_id,),
        )
        row = await cursor.fetchone()
        return (int(row["cnt"]), row["max_ts"]) if row else (0, None)


# --- Parent Chunks ---


async def insert_parent_chunks(chunks: list[dict[str, Any]]) -> None:
    """Bulk insert parent chunks."""
    if not chunks:
        return
    async with get_db() as db:
        await db.executemany(
            """
            INSERT INTO parent_chunks (id, project_id, document_id, source, page, content)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    c["id"],
                    c["project_id"],
                    c["document_id"],
                    c["source"],
                    c["page"],
                    c["content"],
                )
                for c in chunks
            ],
        )
        await db.commit()


async def get_parent_chunks_by_ids(parent_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch parent chunk rows mapped by id."""
    if not parent_ids:
        return {}
    placeholders = ",".join("?" for _ in parent_ids)
    async with get_db() as db:
        cursor = await db.execute(
            f"""
            SELECT id, project_id, document_id, source, page, content
            FROM parent_chunks
            WHERE id IN ({placeholders})
            """,
            parent_ids,
        )
        rows = await cursor.fetchall()
        return {row["id"]: dict(row) for row in rows}


# --- Messages ---


def _format_message_row(row: aiosqlite.Row) -> dict[str, Any]:
    """Convert a SQLite message row to the API response shape."""
    sources_raw = row["sources_json"]
    sources = json.loads(sources_raw) if sources_raw else None
    return {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "sources": sources,
        "model": row["model"],
        "created_at": row["created_at"],
    }


async def insert_message(
    project_id: str,
    role: str,
    content: str,
    sources: list[dict[str, Any]] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Insert a user or assistant message and return the formatted record."""
    msg_id = str(uuid.uuid4())
    created_at = utc_now_iso()
    sources_json = json.dumps(sources) if sources is not None else None
    async with get_db() as db:
        await db.execute(
            """
            INSERT INTO messages (id, project_id, role, content, sources_json, model, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (msg_id, project_id, role, content, sources_json, model, created_at),
        )
        await db.commit()
    return {
        "id": msg_id,
        "role": role,
        "content": content,
        "sources": sources,
        "model": model,
        "created_at": created_at,
    }


async def list_messages(
    project_id: str,
    limit: int = 200,
    before: str | None = None,
) -> list[dict[str, Any]]:
    """Return messages for a project ordered oldest-first, optionally paged before a cursor."""
    async with get_db() as db:
        if before:
            cursor = await db.execute(
                """
                SELECT id, role, content, sources_json, model, created_at
                FROM messages
                WHERE project_id = ? AND created_at < ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (project_id, before, limit),
            )
        else:
            cursor = await db.execute(
                """
                SELECT id, role, content, sources_json, model, created_at
                FROM messages
                WHERE project_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (project_id, limit),
            )
        rows = await cursor.fetchall()
    return [_format_message_row(row) for row in reversed(rows)]


async def load_recent_history(
    project_id: str,
    exclude_message_id: str,
    limit: int = 8,
) -> list[dict[str, str]]:
    """Load up to `limit` prior messages for LLM context, excluding the current user message."""
    async with get_db() as db:
        cursor = await db.execute(
            """
            SELECT role, content
            FROM messages
            WHERE project_id = ? AND id != ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (project_id, exclude_message_id, limit),
        )
        rows = await cursor.fetchall()
    return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]


async def clear_messages(project_id: str) -> int:
    """Delete all messages for a project and return the deleted count."""
    async with get_db() as db:
        cursor = await db.execute("DELETE FROM messages WHERE project_id = ?", (project_id,))
        await db.commit()
        return cursor.rowcount
