"""Provider-neutral embedding interface (policy search).

Documents and queries are separate methods because many embedding models
expect them marked differently (an instruction before queries, a prefix before
passages). Which marking a model needs is the adapter's business, not the
caller's, so callers just say which kind of text they have.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence


class EmbeddingProvider(ABC):
    """Turns text into fixed-length vectors.
    Both methods raise ``AdapterError`` if the service fails or returns
    something unusable, including vectors of the wrong length
    """

    model: str # For model change detection
    dimensions: int

    @abstractmethod
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per passage, in order."""

    @abstractmethod
    async def embed_query(self, text: str) -> list[float]: ...

    async def aclose(self) -> None:
        """Release network resources."""
