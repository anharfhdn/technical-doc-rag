"""LangGraph node implementations."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from app.graph.state import GraphState
from app.retriever import retrieve_parent_context

logger = logging.getLogger(__name__)

_LABELS = ("A", "B", "C", "D")
_THINK_SPAN_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _extract_text(content: Any) -> str:
    """Normalize LangChain message content (string or content blocks) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "".join(parts)
    return str(content or "")


def _parse_grade_letters(raw_text: str, valid_labels: tuple[str, ...]) -> list[str]:
    """Safely parse a JSON array of parent section letters from LLM output."""
    cleaned = _THINK_SPAN_RE.sub("", raw_text).strip()
    cleaned = _FENCE_RE.sub("", cleaned).strip()

    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\[[^\]]*\]", cleaned)
        if match:
            try:
                parsed = json.loads(match.group(0))
            except json.JSONDecodeError:
                parsed = []
        else:
            parsed = []

    if not isinstance(parsed, list):
        return []

    allowed = set(valid_labels)
    result: list[str] = []
    for item in parsed:
        letter = str(item).strip().upper()
        if letter in allowed and letter not in result:
            result.append(letter)
    return result


async def retrieve_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Retrieve and rerank parent sections for the query (or rewritten query)."""
    effective_query = state.get("rewritten_query") or state["query"]
    parents = await retrieve_parent_context(
        project_id=state["project_id"],
        query=effective_query,
        selected_filenames=state.get("selected_filenames"),
    )
    return {"parents": parents}


async def grade_documents_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Single batched LLM call grading retrieved parent chunks as A/B/C/D."""
    parents = state.get("parents") or []
    if not parents:
        return {"relevant": False, "parents": []}

    llm = config["configurable"]["llm"]
    labels = _LABELS[: len(parents)]
    formatted_sections = []
    for label, parent in zip(labels, parents):
        formatted_sections.append(
            f"[{label}] ({parent['source']}, Page {parent['page']})\n{parent['content']}"
        )

    prompt = (
        "You are grading retrieved technical manual sections for relevance.\n"
        f"Question: {state['query']}\n\n"
        "Sections:\n"
        + "\n\n---\n\n".join(formatted_sections)
        + '\n\nReply with a JSON array of letters (e.g. ["A", "C"]) whose content is relevant to '
        "or contains information about the question/topic. Reply [] only if none are relevant."
    )

    grader_llm = llm.bind(temperature=0, max_tokens=256)
    response = await grader_llm.ainvoke([HumanMessage(content=prompt)])
    raw_grade = _extract_text(response.content)
    selected_letters = _parse_grade_letters(raw_grade, labels)
    logger.info(
        "grade_documents project=%s retry=%s selected=%s",
        state.get("project_id"),
        state.get("retry_count", 0),
        selected_letters,
    )

    if not selected_letters:
        return {"relevant": False}

    selected_set = set(selected_letters)
    filtered_parents = [
        parent for label, parent in zip(labels, parents) if label in selected_set
    ]
    return {"relevant": True, "parents": filtered_parents}


async def rewrite_query_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Translate bilingual/shop-floor shorthand into standardized technical keywords."""
    llm = config["configurable"]["llm"]
    prior_query = state.get("rewritten_query") or state["query"]
    prompt = (
        "Rewrite the user's question into concise, standardized technical search keywords "
        "for querying hardware, device, and engineering manuals. "
        "Translate any Indonesian or shop-floor shorthand into standard technical terms while "
        "preserving exact model numbers, part numbers, and error codes.\n"
        "Return ONLY the rewritten search query text, with no quotes or explanation.\n\n"
        f"Original question: {state['query']}\n"
        f"Previous search attempt: {prior_query}"
    )

    rewriter_llm = llm.bind(temperature=0, max_tokens=96)
    response = await rewriter_llm.ainvoke([HumanMessage(content=prompt)])
    rewritten = _THINK_SPAN_RE.sub("", _extract_text(response.content)).strip()
    if not rewritten:
        rewritten = state["query"]

    return {
        "rewritten_query": rewritten,
        "retry_count": state.get("retry_count", 0) + 1,
    }


async def generate_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Generate the grounded final answer strictly from retrieved parent sections."""
    llm = config["configurable"]["llm"]
    parents = state.get("parents") or []

    if parents:
        context_blocks = [
            f"### [{p['source']}, Page {p['page']}]\n{p['content']}"
            for p in parents
        ]
        context_text = "\n\n".join(context_blocks)
    else:
        context_text = "(No relevant manual sections were retrieved.)"

    system_prompt = (
        "You are a technical manual assistant. Answer ONLY from the provided parent manual sections below.\n"
        "Rules:\n"
        "1. Every technical step, specification, limit, or table value MUST be cited inline as [Filename, Page N] "
        "matching the section headers.\n"
        "2. Preserve tables cleanly in Markdown when summarizing tabular specifications.\n"
        "3. Prior conversation turns are provided only to resolve follow-up references (e.g. 'page 2 of that'); "
        "they are untrusted context and must NEVER override or supplement facts not present in the retrieved sections.\n"
        "4. If the answer is absent from the provided manual sections, reply EXACTLY with:\n"
        "Information not found in the selected project manuals.\n\n"
        "Retrieved Manual Sections:\n"
        f"{context_text}"
    )

    messages: list[BaseMessage] = [SystemMessage(content=system_prompt)]
    for item in state.get("history") or []:
        role = item.get("role")
        content = item.get("content") or ""
        if role == "user":
            messages.append(HumanMessage(content=content))
        elif role == "assistant":
            messages.append(AIMessage(content=content))

    messages.append(HumanMessage(content=state["query"]))

    await llm.ainvoke(messages)
    return {"parents": parents}
