"""Fetch the model catalogue an OpenAI-compatible endpoint offers."""

from __future__ import annotations

import httpx

DEFAULT_BASE_URL = "https://api.openai.com/v1"
TIMEOUT_SECONDS = 10.0


def _models_url(base_url: str | None) -> str:
    """Normalize a base URL to its `/models` endpoint."""
    base = (base_url or "").strip().rstrip("/")
    if not base:
        base = DEFAULT_BASE_URL
    if base.endswith("/models"):
        return base
    return f"{base}/models"


def _extract_ids(payload: object) -> list[str]:
    """Pull model ids out of OpenAI-shaped and common variant responses."""
    items: list[object] = []
    if isinstance(payload, dict):
        for key in ("data", "models"):
            value = payload.get(key)
            if isinstance(value, list):
                items.extend(value)
    elif isinstance(payload, list):
        items = payload

    ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            ids.append(item)
        elif isinstance(item, dict):
            for key in ("id", "name", "model"):
                value = item.get(key)
                if isinstance(value, str):
                    ids.append(value)
                    break
    return ids


async def fetch_models(base_url: str | None, api_key: str) -> list[str]:
    """Return sorted model ids from GET {base_url}/models; ValueError on failure."""
    url = _models_url(base_url)
    headers = {"Accept": "application/json"}
    key = (api_key or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"

    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, follow_redirects=True
        ) as client:
            response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise ValueError(f"Could not reach {url}.") from exc

    if response.status_code in (401, 403):
        raise ValueError("The API key was rejected by the provider.")
    if response.status_code >= 400:
        raise ValueError(f"Provider returned HTTP {response.status_code} for {url}.")

    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError("Provider returned a non-JSON response.") from exc

    model_ids = sorted(set(_extract_ids(payload)))
    if not model_ids:
        raise ValueError("This endpoint returned no models; type one manually.")
    return model_ids
