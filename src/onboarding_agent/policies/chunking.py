"""Sections -> passages small enough to embed and precise enough to cite.

A chunk never spans two sections, so its heading path is always the right
citation. Within a section, paragraphs are packed up to ``max_chars``; a
paragraph that is too long on its own is split at sentence ends, and only as a
last resort at word boundaries. The cap is in characters, not tokens: roughly
4 characters per English token puts the default 1,800 at ~450 tokens, far
below the model's input limit, so no tokenizer dependency is needed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from onboarding_agent.policies.parsing import Section

MAX_CHUNKS_PER_POLICY = 2000  # ~3.5M characters; beyond this the upload is almost certainly wrong

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass
class Chunk:
    text: str
    heading_path: list[str] = field(default_factory=list)
    page: int | None = None


def chunk_sections(sections: list[Section], max_chars: int, title: str = "") -> list[Chunk]:
    """``title`` is dropped from heading paths: a document's top heading usually
    repeats it ("# UK Annual Leave Policy"), which would double up in citations."""
    chunks: list[Chunk] = []
    for section in sections:
        path = [h for h in section.heading_path if h.casefold() != title.casefold()]
        for text in _pack(_pieces(section.text, max_chars), max_chars):
            chunks.append(Chunk(text=text, heading_path=path, page=section.page))
    return chunks


def embedding_text(title: str, chunk: Chunk) -> str:
    """The text actually embedded: the chunk with its title and heading path in front.

    A passage like "You may carry over up to 5 days" says nothing about *what*
    carries over; "Leave Policy > Annual leave > Carrying over" does. The
    stored chunk text stays without this header.
    """
    header = " > ".join([title, *chunk.heading_path])
    if chunk.page is not None and not chunk.heading_path:
        header += f" (page {chunk.page})"
    return f"{header}\n\n{chunk.text}"


def _pieces(text: str, max_chars: int) -> list[tuple[str, bool]]:
    """(piece, starts a new paragraph): paragraphs, with any longer than ``max_chars`` split up.

    The flag lets ``_pack`` rejoin pieces of one paragraph with a space, not a blank line.
    """
    pieces: list[tuple[str, bool]] = []
    for para in (p.strip() for p in text.split("\n\n")):
        if not para:
            continue
        if len(para) <= max_chars:
            pieces.append((para, True))
            continue
        parts: list[str] = []
        for sentence in _SENTENCE_END.split(para):
            parts += [sentence] if len(sentence) <= max_chars else _split_words(sentence, max_chars)
        pieces += [(part, i == 0) for i, part in enumerate(parts)]
    return pieces


def _split_words(text: str, max_chars: int) -> list[str]:
    out: list[str] = []
    current = ""
    for word in text.split():
        # A single "word" longer than the cap (a URL, a table row with no spaces) is cut hard.
        while len(word) > max_chars:
            if current:
                out.append(current)
                current = ""
            out.append(word[:max_chars])
            word = word[max_chars:]
        if current and len(current) + 1 + len(word) > max_chars:
            out.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word
    if current:
        out.append(current)
    return out


def _pack(pieces: list[tuple[str, bool]], max_chars: int) -> list[str]:
    """Join consecutive pieces into chunks of at most ``max_chars``."""
    chunks: list[str] = []
    current = ""
    for piece, new_paragraph in pieces:
        joined = (current + ("\n\n" if new_paragraph else " ") + piece) if current else piece
        if len(joined) <= max_chars:
            current = joined
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks
