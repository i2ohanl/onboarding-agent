"""The conversation's citation references: ``[P1]``, ``[P2]``... -> the policy passage.

``search_policies`` registers each passage it returns and shows the model its
reference; the model writes the reference after a statement; the core (tool
loop's citation filter) swaps it for a ``Citation`` event. References last for the whole
conversation, because the model may cite a passage it found several turns ago.
The same passage found again keeps its reference, so one fact isn't cited
under two numbers.

A Pydantic model so it can be saved with the conversation (``Conversation.citations``).
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from onboarding_agent.models.policies.policy import PolicyHit

REF_PREFIX = "P"
REF_PATTERN = re.compile(r"P\d{1,4}")
# What the model writes after a statement: "[P2]", or several at once: "[P1, P3]" / "[P1][P3]".
MARKER_PATTERN = re.compile(r"\[\s*P\d{1,4}(?:\s*,\s*P\d{1,4})*\s*\]")
_MARKER_WITH_SPACE = re.compile(r"[ \t]*" + MARKER_PATTERN.pattern)


def strip_markers(text: str) -> str:
    """Stored answer text without its markers: "25 days [P1]." -> "25 days."
    (the live stream does this as it goes; this is for redisplaying old messages)."""
    return _MARKER_WITH_SPACE.sub("", text)


def _key(hit: PolicyHit) -> tuple[object, ...]:
    return (hit.policy_id, tuple(hit.section), hit.page, hit.text)


class CitationRegistry(BaseModel):
    refs: dict[str, PolicyHit] = {}

    def add(self, hit: PolicyHit) -> str:
        """The passage's reference, e.g. "P3": its existing one, or the next free number."""
        for ref, known in self.refs.items():
            if _key(known) == _key(hit):
                return ref
        ref = f"{REF_PREFIX}{len(self.refs) + 1}"
        self.refs[ref] = hit
        return ref

    def get(self, ref: str) -> PolicyHit | None:
        return self.refs.get(ref)
