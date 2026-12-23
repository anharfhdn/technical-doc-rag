"""Shared test setup: isolate data/model-cache paths before app imports."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# app.config reads these at import time, before any fixture can run.
_STATE_DIR = Path(tempfile.mkdtemp(prefix="techrag-tests-"))
os.environ.setdefault("MODEL_CACHE_DIR", str(_STATE_DIR / "model_cache"))
os.environ["DATA_DIR"] = str(_STATE_DIR / "data")
os.environ.pop("CREDENTIALS_SECRET", None)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app import crypto  # noqa: E402
from app import database  # noqa: E402


@pytest.fixture(autouse=True)
async def isolated_db(tmp_path, monkeypatch):
    """Per-test DB + Fernet key in tmp_path, schema ready, cached state reset."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(crypto, "KEY_FILE", tmp_path / ".credential_key")
    monkeypatch.setattr(crypto, "DATA_DIR", tmp_path)
    monkeypatch.setattr(crypto, "_fernet", None)
    monkeypatch.delenv("CREDENTIALS_SECRET", raising=False)
    await database.init_db()
