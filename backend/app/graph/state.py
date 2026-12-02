"""LangGraph state definition."""

from typing import TypedDict


class GraphState(TypedDict):
    project_id: str
    query: str
    selected_filenames: list[str] | None
    history: list[dict]
    parents: list[dict]
    relevant: bool
    retry_count: int
    rewritten_query: str | None
