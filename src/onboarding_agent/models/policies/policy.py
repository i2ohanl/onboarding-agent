"""HR policy documents, their searchable chunks, and search results.

No versioning in v1 (POC scope): each policy has one stable ``policy_id`` and
re-uploading it replaces the stored document. ``effective_date`` is plain
metadata shown in citations, not used to choose between documents.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import ClassVar

from pydantic import BaseModel, Field

from onboarding_agent.models.core.common import Conditions, DataOwner, StrictModel

POLICY_ID = r"^[a-z][a-z0-9_-]*$"


def citation_label(title: str, effective_date: date | None) -> str:
    """Short, speakable reference used in citation events."""
    if effective_date is None:
        return title
    return f"{title} (effective {effective_date.isoformat()})"


class PolicyUpload(StrictModel):
    """What HR provides alongside the file. Strict, so a misspelt key
    (``applies-to``) fails instead of silently making the policy apply to everyone."""

    policy_id: str = Field(pattern=POLICY_ID, description="Stable id; re-upload replaces")
    title: str = Field(min_length=1, max_length=200)
    applies_to: Conditions = Conditions()
    effective_date: date | None = None


class PolicyDocument(BaseModel):
    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    policy_id: str = Field(pattern=POLICY_ID, description="Stable id; re-upload replaces")
    title: str = Field(min_length=1)
    content: str = Field(min_length=1, description="Extracted text (markdown)")
    applies_to: Conditions = Conditions()
    effective_date: date | None = None
    source_filename: str | None = None
    uploaded_at: datetime | None = None
    embedding_model: str | None = Field(default=None, description="Model its chunks were embedded with")
    chunk_count: int = 0

    @property
    def citation_label(self) -> str:
        return citation_label(self.title, self.effective_date)


class PolicyChunk(BaseModel):
    """One searchable passage of a policy, stored with everything a citation needs.

    ``audience`` holds an entry for EVERY filterable attribute, ``None`` meaning
    "everyone". Vector-search filters can't match an empty list or a missing
    field, so "no restriction" has to be stored explicitly (see policies/audience.py).
    """

    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    policy_id: str
    chunk_index: int = Field(ge=0)
    title: str
    section: list[str] = Field(default=[], description="Heading path, e.g. ['Annual leave', 'Carrying over']")
    page: int | None = Field(default=None, description="PDF page (1-based); PDFs have no reliable headings")
    effective_date: date | None = None
    text: str = Field(min_length=1)
    audience: dict[str, list[str] | None]
    embedding_model: str
    embedding: list[float]


class PolicyHit(BaseModel):
    """A search result: the passage plus what the agent needs to cite it."""

    policy_id: str
    title: str
    section: list[str] = []
    page: int | None = None
    effective_date: date | None = None
    text: str
    score: float = Field(description="Vector-search score, 0..1, higher is closer")

    @property
    def citation_label(self) -> str:
        label = citation_label(self.title, self.effective_date)
        where = " > ".join(self.section) if self.section else (f"page {self.page}" if self.page else "")
        return f"{label}, {where}" if where else label
