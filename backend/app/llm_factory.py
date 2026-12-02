"""Per-request BYOK LLM factory."""

from langchain_openai import ChatOpenAI


def build_llm(api_key: str, base_url: str | None, model: str) -> ChatOpenAI:
    """Construct a streaming ChatOpenAI client from per-request BYOK credentials."""
    return ChatOpenAI(
        api_key=api_key,
        base_url=base_url or None,
        model=model,
        streaming=True,
        temperature=0,
        timeout=60,
        max_retries=1,
    )
