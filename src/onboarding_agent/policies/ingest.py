"""Upload -> validate -> parse -> chunk -> embed -> store, for one policy.

Everything that can be checked without the embedding service or the database
is checked first, so a typo in ``applies_to`` or an unreadable file fails
fast with a clear message and nothing is stored. The store swaps old and new
chunks in one transaction, so a failed re-upload leaves the previous version
searchable rather than half of each.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.interfaces.embeddings import EmbeddingProvider
from onboarding_agent.config_loader import format_validation_error
from onboarding_agent.models.core.attributes import validate_conditions
from onboarding_agent.models.company.company import CompanyConfig
from onboarding_agent.models.policies.policy import PolicyChunk, PolicyDocument, PolicyUpload
from onboarding_agent.policies.audience import encode_audience, filterable_attributes
from onboarding_agent.policies.chunking import MAX_CHUNKS_PER_POLICY, chunk_sections, embedding_text
from onboarding_agent.policies.parsing import ParseError, parse_policy_file, sections_to_markdown
from onboarding_agent.policies.store import PolicyStore, StoreError


class IngestionError(Exception):
    """The policy wasn't stored. The message is meant for HR admins; nothing was changed."""


@dataclass(frozen=True)
class IngestResult:
    policy_id: str
    chunk_count: int


def validate_upload(metadata: PolicyUpload | dict[str, Any], company: CompanyConfig) -> PolicyUpload:
    """Check upload metadata, including ``applies_to`` against the company's attributes."""
    try:
        upload = metadata if isinstance(metadata, PolicyUpload) else PolicyUpload.model_validate(metadata)
    except ValidationError as exc:
        raise IngestionError(f"policy details are invalid:\n{format_validation_error(exc)}") from exc
    problems = validate_conditions(upload.applies_to, company.custom_fields, f"policy '{upload.policy_id}' applies_to")
    if problems:
        raise IngestionError("\n".join(problems))
    return upload


async def ingest_policy(
    metadata: PolicyUpload | dict[str, Any],
    filename: str,
    data: bytes,
    *,
    company: CompanyConfig,
    embedder: EmbeddingProvider,
    store: PolicyStore,
) -> IngestResult:
    upload = validate_upload(metadata, company)
    try:
        sections = parse_policy_file(filename, data)
    except ParseError as exc:
        raise IngestionError(str(exc)) from exc

    chunks = chunk_sections(sections, company.embeddings.max_chunk_chars, title=upload.title)
    if len(chunks) > MAX_CHUNKS_PER_POLICY:
        raise IngestionError(
            f"'{filename}' would make {len(chunks)} passages (limit {MAX_CHUNKS_PER_POLICY}); split it into several policies"
        )

    try:
        vectors = await embedder.embed_documents([embedding_text(upload.title, c) for c in chunks])
    except AdapterError as exc:
        raise IngestionError(f"couldn't index '{filename}' for search: {exc}") from exc

    audience = encode_audience(upload.applies_to, filterable_attributes(company.custom_fields))
    stored = [
        PolicyChunk(
            policy_id=upload.policy_id, chunk_index=i, title=upload.title, section=c.heading_path, page=c.page,
            effective_date=upload.effective_date, text=c.text, audience=audience,
            embedding_model=embedder.model, embedding=v,
        )
        for i, (c, v) in enumerate(zip(chunks, vectors, strict=True))
    ]
    document = PolicyDocument(
        policy_id=upload.policy_id, title=upload.title, content=sections_to_markdown(sections),
        applies_to=upload.applies_to, effective_date=upload.effective_date, source_filename=filename,
        uploaded_at=datetime.now(UTC), embedding_model=embedder.model, chunk_count=len(stored),
    )
    try:
        await store.replace_policy(document, stored)
    except StoreError as exc:
        raise IngestionError(str(exc)) from exc
    return IngestResult(policy_id=upload.policy_id, chunk_count=len(stored))
