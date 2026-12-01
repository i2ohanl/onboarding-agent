"""Find the policy passages that answer a question, among those that apply to the employee.

The audience filter runs inside the vector search, not after it: filtering
afterwards could leave an Austin employee with zero results because the top
matches were all London-only, and would make "what does London get?" leak
London-only text to everyone.

The employee comes from the caller (the agent core takes it from the signed-in
session, never from the model's tool input; see TODO.md). Deciding whether the
hits actually answer the question, and saying "I don't know" when they don't,
is the agent core's job; ``min_score`` is only a coarse cut-off until the
evaluation set (component 13) gives us a calibrated one.
"""

from __future__ import annotations

from typing import Any

from onboarding_agent.adapters.interfaces.embeddings import EmbeddingProvider
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.policies.audience import employee_filter
from onboarding_agent.policies.store import PolicyStore

MAX_QUESTION_CHARS = 2000  # a question longer than this is noise for a single query vector
MAX_LIMIT = 20


async def search_policies(
    question: str,
    employee: Employee,
    *,
    embedder: EmbeddingProvider,
    store: PolicyStore,
    attributes: list[str],
    limit: int = 5,
    min_score: float | None = None,
) -> list[PolicyHit]:
    """Best-matching passages first. Raises ``AdapterError`` / ``StoreError`` if a service fails:
    an outage must not look like "no policy covers this"."""
    question = " ".join(question.split())[:MAX_QUESTION_CHARS]
    if not question:
        return []
    limit = max(1, min(limit, MAX_LIMIT))

    vector = await embedder.embed_query(question)
    hits = await store.vector_search(
        vector,
        search_filter(employee, attributes, embedder.model),
        limit=limit,
        # More candidates than results makes approximate search find the true nearest ones.
        num_candidates=max(100, limit * 20),
    )
    if min_score is not None:
        hits = [h for h in hits if h.score >= min_score]
    return hits


def search_filter(employee: Employee, attributes: list[str], embedding_model: str) -> dict[str, Any]:
    audience = employee_filter(employee, attributes)["$and"]
    return {"$and": [{"embedding_model": {"$eq": embedding_model}}, *audience]}
