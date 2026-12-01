"""Ollama embeddings (POST /api/embed), running on the company's own hardware.

The address comes from ``OLLAMA_URL`` rather than company.yaml: it is
``localhost`` on a developer's Mac (Ollama runs natively there to use the GPU)
and a Compose service name in deployment, while the company config is the same
in both.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.interfaces.embeddings import EmbeddingProvider
from onboarding_agent.models.company.company import EmbeddingConfig

URL_ENV = "OLLAMA_URL"
DEFAULT_URL = "http://localhost:11434"


class OllamaEmbeddingProvider(EmbeddingProvider):
    def __init__(
        self,
        config: EmbeddingConfig,
        *,
        base_url: str = DEFAULT_URL,
        batch_size: int = 16,
        timeout_s: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = config.model
        self.dimensions = config.dimensions
        self._query_prefix = config.query_prefix
        self._document_prefix = config.document_prefix
        self._batch_size = batch_size
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(base_url=self._base_url, timeout=timeout_s)

    @classmethod
    def from_config(cls, config: EmbeddingConfig, env: Mapping[str, str]) -> OllamaEmbeddingProvider:
        return cls(config, base_url=env.get(URL_ENV) or DEFAULT_URL)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        # Batches keep each request small enough to finish well inside the timeout.
        for start in range(0, len(texts), self._batch_size):
            batch = [self._document_prefix + t for t in texts[start : start + self._batch_size]]
            vectors += await self._embed(batch)
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([self._query_prefix + text]))[0]

    async def _embed(self, inputs: list[str]) -> list[list[float]]:
        payload = {
            "model": self.model,
            "input": inputs,
            "dimensions": self.dimensions,
            # Disable auto truncation of input text while embedding
            "truncate": False,
        }
        try:
            resp = await self._client.post("/api/embed", json=payload)
        except httpx.HTTPError as exc:
            raise AdapterError(f"couldn't reach Ollama at {self._base_url} (is it running?): {exc!r}") from exc

        body = _json(resp)
        if resp.is_error:
            detail = body.get("error") if isinstance(body, dict) else None
            if resp.status_code == 404:
                raise AdapterError(f"Ollama doesn't have model '{self.model}'; run: ollama pull {self.model}")
            raise AdapterError(f"Ollama returned {resp.status_code} for embeddings: {detail or resp.text[:200]}")
        return self._check_vectors(body, expected=len(inputs))

    def _check_vectors(self, body: Any, expected: int) -> list[list[float]]:
        vectors = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(vectors, list) or len(vectors) != expected:
            got = len(vectors) if isinstance(vectors, list) else "no"
            raise AdapterError(f"Ollama returned {got} embeddings for {expected} inputs")
        for v in vectors:
            if not isinstance(v, list) or len(v) != self.dimensions:
                got = len(v) if isinstance(v, list) else type(v).__name__
                # An older Ollama ignores "dimensions" and returns the model's full length.
                raise AdapterError(
                    f"Ollama returned vectors of length {got}, expected {self.dimensions} "
                    f"(check that the Ollama version supports 'dimensions' for '{self.model}')"
                )
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v):
                raise AdapterError("Ollama returned a vector with non-numeric or non-finite values")
        return [[float(x) for x in v] for v in vectors]


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError as exc:
        if resp.is_error:
            return None  # error pages may be HTML; the status code is reported instead
        raise AdapterError("Ollama returned a non-JSON response for embeddings") from exc
