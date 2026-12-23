"""Tests for Fernet credential encryption helpers."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app import crypto


def test_encrypt_decrypt_round_trip():
    token = crypto.encrypt_str("sk-super-secret")
    assert token != "sk-super-secret"
    assert crypto.decrypt_str(token) == "sk-super-secret"


def test_decrypt_with_wrong_key_raises_value_error():
    foreign = Fernet(Fernet.generate_key()).encrypt(b"sk-abc").decode("ascii")
    with pytest.raises(ValueError, match="could not be decrypted"):
        crypto.decrypt_str(foreign)


def test_mask_key_shapes():
    assert crypto.mask_key("") == ""
    assert crypto.mask_key("short") == "*****"
    key = "sk-1234567890abcdef"
    masked = crypto.mask_key(key)
    assert masked == f"{key[:6]}…{key[-4:]}"
    assert key not in masked


def test_env_key_takes_precedence_over_file(monkeypatch, tmp_path):
    monkeypatch.setenv("CREDENTIALS_SECRET", "env-provided-key")
    crypto.KEY_FILE.write_text("file-key", encoding="utf-8")
    assert crypto._load_key() == b"env-provided-key"


def test_key_file_generated_once_and_reused():
    first = crypto._load_key()
    assert crypto.KEY_FILE.is_file()
    assert crypto.KEY_FILE.read_bytes() == first
    assert crypto.KEY_FILE.stat().st_mode & 0o777 == 0o600
    assert crypto._load_key() == first
