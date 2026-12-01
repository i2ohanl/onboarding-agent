"""Uploaded policy file -> sections (heading path + text).

Every format comes out as the same ``Section`` list so chunking and citations
don't care where the text came from. Headings are kept because they are what a
citation points at ("Leave Policy > Annual leave > Carrying over").

Uploaded files are untrusted input: anything the parsing libraries choke on is
turned into a ``ParseError`` with a message HR can act on, never a crash.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import PurePath

MAX_FILE_BYTES = 20 * 1024 * 1024  # a policy handbook is well under this; larger is likely a mistake

FORMATS = {".md": "markdown", ".markdown": "markdown", ".docx": "docx", ".pdf": "pdf"}


class ParseError(Exception):
    """The file can't be read as a policy. The message is meant for HR admins."""


@dataclass
class Section:
    heading_path: list[str] = field(default_factory=list)
    text: str = ""
    page: int | None = None  # PDFs only


def parse_policy_file(filename: str, data: bytes) -> list[Section]:
    """Parse by file extension, after checking the content really is that format."""
    fmt = FORMATS.get(PurePath(filename).suffix.lower())
    if fmt is None:
        raise ParseError(f"'{filename}': unsupported file type; upload {', '.join(sorted(FORMATS))}")
    if not data:
        raise ParseError(f"'{filename}' is empty")
    if len(data) > MAX_FILE_BYTES:
        raise ParseError(f"'{filename}' is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")

    sections = {"markdown": _parse_markdown, "docx": _parse_docx, "pdf": _parse_pdf}[fmt](filename, data)
    sections = [s for s in sections if s.text]
    if not sections:
        raise ParseError(f"'{filename}' contains no text")
    return sections


def sections_to_markdown(sections: list[Section]) -> str:
    """Readable full text, stored on the policy document for HR to view."""
    parts: list[str] = []
    last_path: list[str] = []
    for s in sections:
        if s.heading_path and s.heading_path != last_path:
            # Re-emit every heading below the part of the path that's unchanged, so a
            # parent heading with no text of its own ("# Leave" then "## Annual") isn't lost.
            same = 0
            while same < min(len(s.heading_path), len(last_path)) and s.heading_path[same] == last_path[same]:
                same += 1
            parts += [f"{'#' * (i + 1)} {s.heading_path[i]}" for i in range(same, len(s.heading_path))]
            last_path = s.heading_path
        elif s.page is not None:
            parts.append(f"<!-- page {s.page} -->")
        parts.append(s.text)
    return "\n\n".join(parts)


# -- markdown ---------------------------------------------------------------

_ATX_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _parse_markdown(filename: str, data: bytes) -> list[Section]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError(f"'{filename}' is not UTF-8 text") from exc

    builder = _SectionBuilder()
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence  # a "# comment" inside a code block is not a heading
        m = None if in_fence else _ATX_HEADING.match(line)
        if m:
            builder.heading(len(m.group(1)), m.group(2))
        else:
            builder.line(line)
    return builder.finish()


# -- docx -------------------------------------------------------------------

_HEADING_STYLE = re.compile(r"^heading (\d)$", re.IGNORECASE)


def _parse_docx(filename: str, data: bytes) -> list[Section]:
    import docx  # python-docx; imported here so markdown-only use doesn't load lxml
    from docx.table import Table

    try:
        document = docx.Document(io.BytesIO(data))
        blocks = list(document.iter_inner_content())
    except Exception as exc:  # noqa: BLE001 - untrusted file; any library error means "unreadable"
        raise ParseError(f"'{filename}' isn't a readable Word document (.docx)") from exc

    builder = _SectionBuilder()
    for block in blocks:
        if isinstance(block, Table):
            for row in block.rows:
                # Merged cells come back once per grid column; keep one copy.
                cells: list[str] = []
                for cell in row.cells:
                    t = " ".join(cell.text.split())
                    if t and (not cells or cells[-1] != t):
                        cells.append(t)
                if cells:
                    builder.line(" | ".join(cells))
            builder.line("")
            continue
        style = (block.style.name if block.style is not None else "") or ""
        text = block.text.strip()
        # Word's Title sits above Heading 1, so Heading 1 nests under it (level 0 < 1).
        level = 0 if style.lower() == "title" else _heading_level(style)
        if level is not None and text:
            builder.heading(level, text)
        elif text:
            builder.line(f"- {text}" if style.lower().startswith("list") else text)
            builder.line("")  # each Word paragraph is its own paragraph
    return builder.finish()


def _heading_level(style: str) -> int | None:
    m = _HEADING_STYLE.match(style.strip())
    return int(m.group(1)) if m else None


# -- pdf --------------------------------------------------------------------

def _parse_pdf(filename: str, data: bytes) -> list[Section]:
    from pypdf import PdfReader

    if not data.startswith(b"%PDF"):
        raise ParseError(f"'{filename}' isn't a PDF file")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError(f"'{filename}' is password-protected; upload an unprotected copy")
        # PDFs carry no reliable heading structure, so the page number is the citation.
        sections = [Section(text=_clean(page.extract_text() or ""), page=i) for i, page in enumerate(reader.pages, 1)]
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - untrusted file; any library error means "unreadable"
        raise ParseError(f"'{filename}' isn't a readable PDF") from exc
    if not any(s.text for s in sections):
        raise ParseError(f"'{filename}' has no extractable text (is it a scanned image?)")
    return sections


# -- shared -----------------------------------------------------------------

class _SectionBuilder:
    """Collects lines under the current heading path; a new heading closes the section."""

    def __init__(self) -> None:
        self._sections: list[Section] = []
        self._stack: list[tuple[int, str]] = []  # (level, title)
        self._lines: list[str] = []

    def heading(self, level: int, title: str) -> None:
        self._flush()
        while self._stack and self._stack[-1][0] >= level:
            self._stack.pop()
        self._stack.append((level, " ".join(title.split())))

    def line(self, line: str) -> None:
        self._lines.append(line)

    def finish(self) -> list[Section]:
        self._flush()
        return self._sections

    def _flush(self) -> None:
        text = _clean("\n".join(self._lines))
        if text:
            self._sections.append(Section(heading_path=[t for _, t in self._stack], text=text))
        self._lines = []


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()
