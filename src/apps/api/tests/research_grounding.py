"""A Gemini-shaped grounding response turned into ``ResearchEvidence``, for test fixtures.

Production search now reads OpenAI url citations (``researched_text.cited_facts``); several
research tests still describe their recorded facts in this shape.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.schemas.research import ResearchEvidence, ResearchFact, ResearchSource
from app.services.researched_text import ResearchUnavailable


def evidence_from_response(response: Any) -> ResearchEvidence:
    candidates = getattr(response, "candidates", None) or []
    grounding = getattr(candidates[0], "grounding_metadata", None) if candidates else None
    chunks = getattr(grounding, "grounding_chunks", None) or []
    supports = getattr(grounding, "grounding_supports", None) or []
    facts = []
    for support in supports[:30]:
        text = str(getattr(getattr(support, "segment", None), "text", "") or "").strip()
        if not text or len(text) > 3000:
            continue
        sources = []
        for index in (getattr(support, "grounding_chunk_indices", None) or [])[:8]:
            if not isinstance(index, int) or not 0 <= index < len(chunks):
                continue
            web = getattr(chunks[index], "web", None)
            try:
                source = ResearchSource(
                    title=str(getattr(web, "title", "") or "Source")[:300],
                    url=str(getattr(web, "uri", "") or ""),
                )
            except ValueError:
                continue
            if source not in sources:
                sources.append(source)
        if sources:
            facts.append(ResearchFact(id=f"fact-{len(facts)}", text=text, sources=sources))
    html = str(
        getattr(getattr(grounding, "search_entry_point", None), "rendered_content", "") or ""
    )
    # Search attribution must accompany grounded answers, including after save.
    if not facts or not html or len(html) > 100000:
        raise ResearchUnavailable(
            "Search returned no usable source-backed facts. The edit is unchanged."
        )
    return ResearchEvidence(
        facts=facts, retrieved_at=datetime.now(UTC).isoformat(), search_entry_html=html
    )
