"""Fernet encryption helpers for stored provider credentials."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.config import DATA_DIR

KEY_ENV_VAR = "CREDENTIALS_SECRET"
KEY_FILE = DATA_DIR / ".credential_key"

_fernet: Fernet | None = None
_lock = threading.Lock()


def _load_key() -> bytes:
    """Return the Fernet key: env var if set, else a persisted generated key."""
    env_key = os.environ.get(KEY_ENV_VAR, "").strip()
    if env_key:
        return env_key.encode("utf-8")

    if KEY_FILE.is_file():
        existing = KEY_FILE.read_text(encoding="utf-8").strip()
        if existing:
            return existing.encode("utf-8")

    key = Fernet.generate_key()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key.decode("ascii"), encoding="utf-8")
    try:
        KEY_FILE.chmod(0o600)
    except OSError:  # pragma: no cover - best effort on exotic filesystems
        pass
    return key


def get_fernet() -> Fernet:
    """Return a process-wide Fernet instance (lazily initialized)."""
    global _fernet
    with _lock:
        if _fernet is None:
            _fernet = Fernet(_load_key())
        return _fernet


def encrypt_str(plain: str) -> str:
    return get_fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_str(token: str) -> str:
    try:
        return get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError(
            "Stored credential could not be decrypted (encryption key mismatch)."
        ) from exc


def mask_key(plain_key: str) -> str:
    key = plain_key.strip()
    if not key:
        return ""
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:6]}…{key[-4:]}"
