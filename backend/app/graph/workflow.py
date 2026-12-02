"""Compiled LangGraph workflow for project-scoped manual RAG."""

from typing import Literal

from langgraph.graph import END, StateGraph

from app.config import MAX_RETRIES
from app.graph.nodes import (
    generate_node,
    grade_documents_node,
    retrieve_node,
    rewrite_query_node,
)
from app.graph.state import GraphState


def _route_after_grade(state: GraphState) -> Literal["rewrite_query", "generate"]:
    if not state.get("relevant") and state.get("retry_count", 0) < MAX_RETRIES:
        return "rewrite_query"
    return "generate"


def build_rag_graph():
    """Build and compile the StateGraph."""
    builder = StateGraph(GraphState)
    builder.add_node("retrieve", retrieve_node)
    builder.add_node("grade_documents", grade_documents_node)
    builder.add_node("rewrite_query", rewrite_query_node)
    builder.add_node("generate", generate_node)

    builder.set_entry_point("retrieve")
    builder.add_edge("retrieve", "grade_documents")
    builder.add_conditional_edges(
        "grade_documents",
        _route_after_grade,
        {
            "rewrite_query": "rewrite_query",
            "generate": "generate",
        },
    )
    builder.add_edge("rewrite_query", "retrieve")
    builder.add_edge("generate", END)

    return builder.compile()


rag_graph = build_rag_graph()
