"""HR policy documents.

No versioning in v1 (POC scope): each policy has one stable ``policy_id`` and
re-uploading it replaces the stored document. ``effective_date`` is plain
metadata shown in citations, not used to choose between documents.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import ClassVar

from pydantic import BaseModel, Field

from onboarding_agent.models.common import Conditions, DataOwner


class PolicyDocument(BaseModel):
    __data_owner__: ClassVar[DataOwner] = DataOwner.ORG

    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", description="Stable id; re-upload replaces")
    title: str = Field(min_length=1)
    content: str = Field(min_length=1, description="Extracted text (markdown)")
    applies_to: Conditions = Conditions()
    effective_date: date | None = None
    source_filename: str | None = None
    uploaded_at: datetime | None = None

    @property
    def citation_label(self) -> str:
        """Short, speakable reference used in citation events."""
        if self.effective_date is None:
            return self.title
        return f"{self.title} (effective {self.effective_date.isoformat()})"
