"""Tests for model catalogue URL normalization, parsing, and error mapping."""

from __future__ import annotations

import httpx
import pytest

from app import model_catalog as mc


def _patch_client(monkeypatch, handler):
    real_client = httpx.AsyncClient

    def factory(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def test_models_url_normalization():
    default = "https://api.openai.com/v1/models"
    assert mc._models_url(None) == default
    assert mc._models_url("") == default
    assert mc._models_url("  ") == default
    assert mc._models_url("http://localhost:8000/v1/") == "http://localhost:8000/v1/models"
    assert mc._models_url("http://localhost:8000/v1/models") == "http://localhost:8000/v1/models"


def test_extract_ids_across_payload_shapes():
    assert mc._extract_ids({"data": [{"id": "a"}, {"id": "b"}]}) == ["a", "b"]
    assert mc._extract_ids({"models": ["x", "y"]}) == ["x", "y"]
    assert mc._extract_ids([{"name": "n1"}, {"model": "m1"}]) == ["n1", "m1"]
    assert mc._extract_ids({"data": [{}]}) == []
    assert mc._extract_ids("not-a-payload") == []


async def test_fetch_models_sends_auth_and_sorts(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://localhost:9999/v1/models"
        assert request.headers["Authorization"] == "Bearer sk-test"
        return httpx.Response(200, json={"data": [{"id": "m-b"}, {"id": "m-a"}]})

    _patch_client(monkeypatch, handler)
    assert await mc.fetch_models("http://localhost:9999/v1", "sk-test") == ["m-a", "m-b"]


async def test_fetch_models_rejected_key(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(401, json={}))
    with pytest.raises(ValueError, match="rejected"):
        await mc.fetch_models(None, "sk-bad")


async def test_fetch_models_server_error(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(503, json={}))
    with pytest.raises(ValueError, match="HTTP 503"):
        await mc.fetch_models(None, "sk-ok")


async def test_fetch_models_non_json_response(monkeypatch):
    _patch_client(
        monkeypatch, lambda request: httpx.Response(200, text="<html>login</html>")
    )
    with pytest.raises(ValueError, match="non-JSON"):
        await mc.fetch_models(None, "sk-ok")


async def test_fetch_models_empty_catalogue(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))
    with pytest.raises(ValueError, match="no models"):
        await mc.fetch_models(None, "sk-ok")


async def test_fetch_models_unreachable_endpoint(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _patch_client(monkeypatch, handler)
    with pytest.raises(ValueError, match="Could not reach"):
        await mc.fetch_models("http://localhost:1", "sk-ok")
