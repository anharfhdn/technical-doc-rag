"""Async SQLite persistence layer using aiosqlite."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import aiosqlite

from app.config import DB_PATH, ensure_data_dirs
from app.crypto import decrypt_str, encrypt_str, mask_key


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@asynccontextmanager
async def get_db() -> AsyncIterator[aiosqlite.Connection]:
    ensure_data_dirs()
    conn = await aiosqlite.connect(str(DB_PATH))
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        await conn.close()


async def init_db() -> None:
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

            CREATE TABLE IF NOT EXISTS credentials (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                preset TEXT NOT NULL CHECK(preset IN ('openrouter','deepseek','openai','custom')),
                base_url TEXT,
                api_key_encrypted TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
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
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id, name, description, created_at FROM projects ORDER BY created_at ASC"
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_project(project_id: str) -> dict[str, Any] | None:
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id, name, description, created_at FROM projects WHERE id = ?",
            (project_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_project(name: str, description: str | None = None) -> dict[str, Any]:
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
    async with get_db() as db:
        cursor = await db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        await db.commit()
        return cursor.rowcount > 0


# --- Documents ---


async def list_documents(project_id: str) -> list[dict[str, Any]]:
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
    async with get_db() as db:
        await db.execute(
            "UPDATE documents SET status = ?, chunk_count = ?, error = ? WHERE id = ?",
            (status, chunk_count, error, doc_id),
        )
        await db.commit()


async def delete_document(project_id: str, doc_id: str) -> bool:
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
    async with get_db() as db:
        cursor = await db.execute("DELETE FROM messages WHERE project_id = ?", (project_id,))
        await db.commit()
        return cursor.rowcount


# --- Credentials ---

_CREDENTIAL_COLUMNS = (
    "id, name, preset, base_url, api_key_encrypted, model, is_default, created_at, updated_at"
)


def _mask_encrypted_key(encrypted: str) -> str:
    """Mask a stored key for API responses; unreadable keys are flagged."""
    try:
        return mask_key(decrypt_str(encrypted))
    except ValueError:
        return "••••(unreadable)"


def _credential_public(row: aiosqlite.Row) -> dict[str, Any]:
    """Shape a credential row for API responses (key masked, never decrypted)."""
    return {
        "id": row["id"],
        "name": row["name"],
        "preset": row["preset"],
        "base_url": row["base_url"],
        "model": row["model"],
        "api_key_masked": _mask_encrypted_key(row["api_key_encrypted"]),
        "is_default": bool(row["is_default"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _clear_default_flag(db: aiosqlite.Connection) -> None:
    await db.execute("UPDATE credentials SET is_default = 0")


async def _count_credentials(db: aiosqlite.Connection) -> int:
    cursor = await db.execute("SELECT COUNT(*) AS cnt FROM credentials")
    row = await cursor.fetchone()
    return int(row["cnt"]) if row else 0


async def list_credentials() -> list[dict[str, Any]]:
    """Return all credentials (API key masked) with the default first."""
    async with get_db() as db:
        cursor = await db.execute(
            f"""
            SELECT {_CREDENTIAL_COLUMNS}
            FROM credentials
            ORDER BY is_default DESC, created_at ASC, rowid ASC
            """
        )
        rows = await cursor.fetchall()
    return [_credential_public(row) for row in rows]


async def get_credential(credential_id: str) -> dict[str, Any] | None:
    """Return a single credential (API key masked), or None if missing."""
    async with get_db() as db:
        cursor = await db.execute(
            f"SELECT {_CREDENTIAL_COLUMNS} FROM credentials WHERE id = ?",
            (credential_id,),
        )
        row = await cursor.fetchone()
    return _credential_public(row) if row else None


async def create_credential(
    name: str,
    preset: str,
    api_key: str,
    base_url: str | None = None,
    model: str = "",
    is_default: bool = False,
) -> dict[str, Any]:
    """Insert a credential row; the first one (or is_default) becomes default."""
    now = utc_now_iso()
    credential = {
        "id": str(uuid.uuid4()),
        "name": name,
        "preset": preset,
        "base_url": base_url or None,
        "model": model,
        "is_default": False,
        "created_at": now,
        "updated_at": now,
    }
    async with get_db() as db:
        count = await _count_credentials(db)
        make_default = is_default or count == 0
        if make_default:
            await _clear_default_flag(db)
        credential["is_default"] = make_default
        try:
            await db.execute(
                """
                INSERT INTO credentials
                    (id, name, preset, base_url, api_key_encrypted, model, is_default, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    credential["id"],
                    credential["name"],
                    credential["preset"],
                    credential["base_url"],
                    encrypt_str(api_key),
                    credential["model"],
                    1 if make_default else 0,
                    credential["created_at"],
                    credential["updated_at"],
                ),
            )
        except Exception as exc:
            await db.rollback()
            if "UNIQUE" in str(exc).upper():
                raise ValueError(f'A credential named "{name}" already exists.') from exc
            raise
        await db.commit()
    return await get_credential(credential["id"])  # type: ignore[return-value]


async def update_credential(
    credential_id: str,
    name: str | None = None,
    preset: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    is_default: bool | None = None,
) -> dict[str, Any] | None:
    """Blank api_key keeps the stored key; returns None if the row is missing."""
    sets: list[str] = []
    values: list[Any] = []

    if name is not None:
        sets.append("name = ?")
        values.append(name)
    if preset is not None:
        sets.append("preset = ?")
        values.append(preset)
    if api_key:
        sets.append("api_key_encrypted = ?")
        values.append(encrypt_str(api_key))
    if base_url is not None:
        sets.append("base_url = ?")
        values.append(base_url or None)
    if model is not None:
        sets.append("model = ?")
        values.append(model)

    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id FROM credentials WHERE id = ?", (credential_id,)
        )
        if await cursor.fetchone() is None:
            return None

        if is_default:
            await _clear_default_flag(db)
            sets.append("is_default = 1")
        elif is_default is False:
            sets.append("is_default = 0")

        if not sets:
            return await get_credential(credential_id)

        sets.append("updated_at = ?")
        values.append(utc_now_iso())
        values.append(credential_id)
        try:
            await db.execute(
                f"UPDATE credentials SET {', '.join(sets)} WHERE id = ?",
                values,
            )
        except Exception as exc:
            await db.rollback()
            if "UNIQUE" in str(exc).upper():
                raise ValueError(f'A credential named "{name}" already exists.') from exc
            raise
        await db.commit()
    return await get_credential(credential_id)


async def delete_credential(credential_id: str) -> bool:
    """Delete a credential; if it was the default, the oldest remaining is promoted."""
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT is_default FROM credentials WHERE id = ?", (credential_id,)
        )
        row = await cursor.fetchone()
        if row is None:
            return False
        was_default = bool(row["is_default"])
        await db.execute("DELETE FROM credentials WHERE id = ?", (credential_id,))
        if was_default:
            next_cursor = await db.execute(
                """
                SELECT id FROM credentials
                ORDER BY created_at ASC, rowid ASC
                LIMIT 1
                """
            )
            next_row = await next_cursor.fetchone()
            if next_row:
                await db.execute(
                    "UPDATE credentials SET is_default = 1, updated_at = ? WHERE id = ?",
                    (utc_now_iso(), next_row["id"]),
                )
        await db.commit()
    return True


async def set_default_credential(credential_id: str) -> dict[str, Any] | None:
    """Make a credential the default (clears the flag on all others)."""
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id FROM credentials WHERE id = ?", (credential_id,)
        )
        if await cursor.fetchone() is None:
            return None
        await _clear_default_flag(db)
        await db.execute(
            "UPDATE credentials SET is_default = 1, updated_at = ? WHERE id = ?",
            (utc_now_iso(), credential_id),
        )
        await db.commit()
    return await get_credential(credential_id)


async def resolve_credential(credential_id: str | None = None) -> dict[str, Any] | None:
    """Credential with its decrypted API key; id=None selects the default."""
    async with get_db() as db:
        if credential_id:
            cursor = await db.execute(
                f"SELECT {_CREDENTIAL_COLUMNS} FROM credentials WHERE id = ?",
                (credential_id,),
            )
        else:
            cursor = await db.execute(
                f"""
                SELECT {_CREDENTIAL_COLUMNS} FROM credentials
                WHERE is_default = 1
                LIMIT 1
                """
            )
        row = await cursor.fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "preset": row["preset"],
        "base_url": row["base_url"],
        "model": row["model"],
        "api_key": decrypt_str(row["api_key_encrypted"]),
    }
