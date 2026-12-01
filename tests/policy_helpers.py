"""Builders and fakes shared by the policy tests (no network, no MongoDB)."""

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import Any

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.interfaces.embeddings import EmbeddingProvider
from onboarding_agent.models.policies.policy import PolicyChunk, PolicyDocument, PolicyHit


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of Helvetica text per page (no PDF-writing dependency)."""
    objects: list[bytes] = []
    n_pages = len(pages)
    page_ids = [4 + 2 * i for i in range(n_pages)]
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {n_pages} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {page_ids[i] + 1} 0 R >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


def make_docx() -> bytes:
    import docx

    d = docx.Document()
    d.add_heading("Expenses Policy", level=0)  # "Title" style
    d.add_paragraph("Claim reasonable costs.")
    d.add_heading("Limits", level=1)
    d.add_paragraph("Meals up to £40 per day.", style="List Bullet")
    table = d.add_table(rows=2, cols=2)
    for r, (a, b) in enumerate([("Item", "Limit"), ("Hotel", "£180")]):
        table.cell(r, 0).text, table.cell(r, 1).text = a, b
    d.add_heading("Hotels", level=2)
    d.add_paragraph("Book through the travel portal.")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


class FakeEmbedder(EmbeddingProvider):
    """Deterministic 3-d vectors; records what it was asked to embed."""

    def __init__(self, *, model: str = "fake-embed", fail: bool = False) -> None:
        self.model = model
        self.dimensions = 3
        self.fail = fail
        self.documents: list[str] = []
        self.queries: list[str] = []

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if self.fail:
            raise AdapterError("couldn't reach Ollama at http://localhost:11434 (is it running?)")
        self.documents += texts
        return [[float(len(t) % 7 + 1), 1.0, 0.5] for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        if self.fail:
            raise AdapterError("couldn't reach Ollama")
        self.queries.append(text)
        return [1.0, 0.0, 0.0]


class FakeStore:
    """In-memory PolicyStore: records writes and serves canned hits."""

    def __init__(self, hits: list[PolicyHit] | None = None, *, fail: Exception | None = None) -> None:
        self.saved: dict[str, tuple[PolicyDocument, list[PolicyChunk]]] = {}
        self.hits = hits or []
        self.fail = fail
        self.searches: list[dict[str, Any]] = []

    async def replace_policy(self, document: PolicyDocument, chunks: list[PolicyChunk]) -> None:
        if self.fail:
            raise self.fail
        self.saved[document.policy_id] = (document, chunks)

    async def vector_search(self, vector, filter, *, limit, num_candidates):  # noqa: A002, ANN001
        if self.fail:
            raise self.fail
        self.searches.append({"vector": vector, "filter": filter, "limit": limit, "num_candidates": num_candidates})
        return self.hits[:limit]
