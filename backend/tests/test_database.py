"""Tests for project/document/message CRUD and credential storage rules."""

from __future__ import annotations

import pytest

from app import database


async def test_project_document_message_crud_with_cascade():
    project = await database.create_project("Manuals", "specs")
    assert (await database.get_project(project["id"]))["name"] == "Manuals"
    assert len(await database.list_projects()) == 1

    doc = await database.create_document(project["id"], "manual.pdf")
    assert (await database.get_document(project["id"], doc["id"]))["status"] == "indexing"
    await database.insert_message(project["id"], "user", "hello")
    assert len(await database.list_messages(project["id"])) == 1

    assert await database.delete_document(project["id"], doc["id"]) is True
    await database.delete_project(project["id"])
    assert await database.list_projects() == []
    assert await database.list_messages(project["id"]) == []


async def test_first_credential_becomes_default_and_sorts_first():
    first = await database.create_credential("OpenRouter", "openrouter", "sk-first")
    second = await database.create_credential("DeepSeek", "deepseek", "sk-second")
    assert first["is_default"] is True
    assert second["is_default"] is False
    creds = await database.list_credentials()
    assert [c["id"] for c in creds] == [first["id"], second["id"]]


async def test_duplicate_credential_name_rejected():
    await database.create_credential("OpenRouter", "openrouter", "sk-1")
    with pytest.raises(ValueError, match="already exists"):
        await database.create_credential("OpenRouter", "openrouter", "sk-2")


async def test_blank_api_key_update_keeps_stored_key():
    cred = await database.create_credential("OpenRouter", "openrouter", "sk-original")
    updated = await database.update_credential(cred["id"], api_key="", model="gpt-x")
    assert updated["model"] == "gpt-x"
    resolved = await database.resolve_credential(cred["id"])
    assert resolved["api_key"] == "sk-original"


async def test_update_replaces_key_and_missing_id_returns_none():
    cred = await database.create_credential("OpenRouter", "openrouter", "sk-old")
    await database.update_credential(cred["id"], api_key="sk-new")
    assert (await database.resolve_credential(cred["id"]))["api_key"] == "sk-new"
    assert await database.update_credential("no-such-id", name="x") is None
    assert await database.get_credential("no-such-id") is None


async def test_default_promotion_on_delete():
    a = await database.create_credential("A", "openrouter", "sk-a")
    b = await database.create_credential("B", "deepseek", "sk-b")

    assert await database.delete_credential(a["id"]) is True
    assert (await database.get_credential(b["id"]))["is_default"] is True
    assert (await database.resolve_credential())["id"] == b["id"]
    assert await database.delete_credential("missing") is False


async def test_set_default_and_none_when_no_default_exists():
    a = await database.create_credential("A", "openrouter", "sk-a")
    b = await database.create_credential("B", "deepseek", "sk-b")

    await database.set_default_credential(b["id"])
    defaults = [c["id"] for c in await database.list_credentials() if c["is_default"]]
    assert defaults == [b["id"]]
    assert (await database.resolve_credential())["id"] == b["id"]

    await database.update_credential(b["id"], is_default=False)
    assert await database.resolve_credential() is None
    assert (await database.resolve_credential(a["id"]))["api_key"] == "sk-a"


async def test_api_responses_expose_masked_key_only():
    raw = "sk-abcdef1234567890"
    cred = await database.create_credential("OpenRouter", "openrouter", raw)
    public = await database.get_credential(cred["id"])
    assert raw not in public["api_key_masked"]
    assert public["api_key_masked"].startswith("sk-abc")


async def test_unreadable_stored_key_is_flagged_not_crashing():
    cred = await database.create_credential("OpenRouter", "openrouter", "sk-real")
    async with database.get_db() as db:
        await db.execute(
            "UPDATE credentials SET api_key_encrypted = 'garbage' WHERE id = ?",
            (cred["id"],),
        )
        await db.commit()
    public = await database.get_credential(cred["id"])
    assert public["api_key_masked"] == "••••(unreadable)"
