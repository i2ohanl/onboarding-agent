"""Turns the model's streamed text into ``TextChunk`` and ``Citation`` events.

The model writes "You get 25 days a year [P2]." Clients must get speakable text
("You get 25 days a year.") plus a citation right after the claim it supports
(principle 7). The text arrives in pieces, and a marker can be split across two
pieces ("...a year [P" + "2]."), so a possible start of a marker is held back
until it's clear whether it is one. Spaces before a marker are dropped too, so
"a year [P2]." doesn't become "a year ."; spaces are therefore held back until
the next visible character arrives.

A reference the registry doesn't know (the model made one up) is dropped from
the text and counted in ``unknown``, never shown as a citation.
"""

from __future__ import annotations

import re

from onboarding_agent.models.agent.citations import MARKER_PATTERN, REF_PATTERN, CitationRegistry
from onboarding_agent.models.agent.events import Citation, TextChunk

# Could this tail of the text still grow into a marker? "[", "[P", "[P1, P" ...
_PARTIAL = re.compile(r"\[\s*(?:P\d{0,4}(?:\s*,\s*(?:P\d{0,4})?)*)?\s*$")
_MAX_MARKER = 48  # longer than any real marker list; past this, a lone "[" is just text

Event = TextChunk | Citation


class CitationFilter:
    def __init__(self, registry: CitationRegistry, numbers: dict[str, int] | None = None) -> None:
        self._registry = registry
        self._buffer = ""
        # Footnote numbers for this turn, shared across the turn's model calls.
        self.numbers: dict[str, int] = {} if numbers is None else numbers
        self.unknown: list[str] = []

    def feed(self, text: str) -> list[Event]:
        self._buffer += text
        events: list[Event] = []
        while (match := MARKER_PATTERN.search(self._buffer)) is not None:
            events += self._text(self._buffer[: match.start()].rstrip(" \t"))
            events += self._citations(match.group())
            self._buffer = self._buffer[match.end():]
        hold = len(self._buffer)
        start = self._buffer.rfind("[")
        if start != -1 and len(self._buffer) - start <= _MAX_MARKER and _PARTIAL.fullmatch(self._buffer[start:]):
            hold = start
        while hold > 0 and self._buffer[hold - 1] in " \t":
            hold -= 1
        events += self._text(self._buffer[:hold])
        self._buffer = self._buffer[hold:]
        return events

    def flush(self) -> list[Event]:
        """End of the model's text: whatever is held back is plain text after all."""
        rest, self._buffer = self._buffer, ""
        return self._text(rest)

    def _text(self, text: str) -> list[Event]:
        return [TextChunk(text=text)] if text else []

    def _citations(self, marker: str) -> list[Event]:
        events: list[Event] = []
        for ref in REF_PATTERN.findall(marker):
            hit = self._registry.get(ref)
            if hit is None:
                self.unknown.append(ref)
                continue
            number = self.numbers.setdefault(ref, len(self.numbers) + 1)
            events.append(Citation(number=number, policy_id=hit.policy_id, label=hit.citation_label,
                                   section=tuple(hit.section), page=hit.page))
        return events
