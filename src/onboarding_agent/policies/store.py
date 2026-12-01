"""Policy storage in MongoDB: documents, chunks and the vector index.

Two org-owned collections: ``policies`` (one per policy, the full text for HR)
and ``policy_chunks`` (searchable passages with vectors).

Why ``ensure_ready`` must run before searching: ``$vectorSearch`` against a
missing index returns no results instead of an error, which the agent would
turn into a confident "I don't know". So the store refuses to search until
the index is known to exist, match the config and be queryable.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Protocol

import pymongo
from pymongo import AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError
from pymongo.operations import SearchIndexModel

from onboarding_agent.models.policies.policy import PolicyChunk, PolicyDocument, PolicyHit
from onboarding_agent.policies.audience import AUDIENCE_FIELD, filter_paths

POLICIES = "policies"
CHUNKS = "policy_chunks"
VECTOR_INDEX = "policy_chunks_vector"
# with_transaction retries "transient" errors for up to 120s, and an unreachable server
# counts as transient; without a limit an upload would hang for two minutes when MongoDB is down.
TRANSACTION_TIMEOUT_S = 30


class StoreError(Exception):
    """MongoDB failed or isn't set up for search. The message is meant for operators/HR admins."""


class PolicyStore(Protocol):
    """What ingestion and search need from storage (lets tests use an in-memory fake)."""

    async def replace_policy(self, document: PolicyDocument, chunks: list[PolicyChunk]) -> None: ...

    async def vector_search(
        self, vector: list[float], filter: dict[str, Any], *, limit: int, num_candidates: int
    ) -> list[PolicyHit]: ...


def vector_index_definition(dimensions: int, attributes: list[str]) -> dict[str, Any]:
    return {
        "fields": [
            {"type": "vector", "path": "embedding", "numDimensions": dimensions, "similarity": "cosine"},
            # Search only compares chunks embedded with the current model (see EmbeddingConfig).
            {"type": "filter", "path": "embedding_model"},
            *({"type": "filter", "path": p} for p in filter_paths(attributes)),
        ]
    }


class MongoPolicyStore:
    def __init__(self, client: AsyncMongoClient[dict[str, Any]], db: AsyncDatabase[dict[str, Any]]) -> None:
        self._client = client
        self._policies: AsyncCollection[dict[str, Any]] = db[POLICIES]
        self._chunks: AsyncCollection[dict[str, Any]] = db[CHUNKS]
        self._db = db
        self._ready_for: tuple[int, tuple[str, ...]] | None = None

    # -- setup --------------------------------------------------------------

    async def ensure_ready(self, dimensions: int, attributes: list[str], *, timeout_s: float = 120.0) -> None:
        """Create or update the collections and vector index to match config, 
        then wait until searchable.
        """
        try:
            existing = set(await self._db.list_collection_names())
            for name in (POLICIES, CHUNKS):
                if name not in existing:
                    await self._db.create_collection(name)  # a search index needs the collection to exist
            await self._chunks.create_index("policy_id")
            for name in attributes:
                path = f"{AUDIENCE_FIELD}.{name}"
                await self._chunks.update_many({path: {"$exists": False}}, {"$set": {path: None}})
            await self._ensure_vector_index(vector_index_definition(dimensions, attributes), timeout_s)
        except PyMongoError as exc:
            raise StoreError(f"couldn't prepare MongoDB for policy search: {exc}") from exc
        self._ready_for = (dimensions, tuple(attributes))

    async def _ensure_vector_index(self, definition: dict[str, Any], timeout_s: float) -> None:
        indexes = [i async for i in await self._chunks.list_search_indexes(VECTOR_INDEX)]
        if not indexes:
            await self._chunks.create_search_index(
                SearchIndexModel(name=VECTOR_INDEX, type="vectorSearch", definition=definition)
            )
        elif _normalise(indexes[0].get("latestDefinition")) != _normalise(definition):
            # Drop and recreate: mongodb-atlas-local rejects updateSearchIndex for vector
            # indexes ('"mappings" is required'). Only happens when config changed (new
            # filterable field, new vector size), and search is unavailable until it's rebuilt.
            await self._chunks.drop_search_index(VECTOR_INDEX)
            await self._wait_until_dropped(timeout_s)
            await self._chunks.create_search_index(
                SearchIndexModel(name=VECTOR_INDEX, type="vectorSearch", definition=definition)
            )

        deadline = time.monotonic() + timeout_s
        while True:
            idx = [i async for i in await self._chunks.list_search_indexes(VECTOR_INDEX)]
            current = idx[0] if idx else {}
            # After an update, "queryable" can still refer to the old version; wait for READY too.
            if current.get("queryable") and current.get("status") == "READY" and (
                _normalise(current.get("latestDefinition")) == _normalise(definition)
            ):
                return
            if current.get("status") == "FAILED":
                raise StoreError(f"MongoDB couldn't build the policy search index: {current.get('message', 'no details')}")
            if time.monotonic() > deadline:
                raise StoreError(f"the policy search index wasn't ready after {timeout_s:.0f}s (status: {current.get('status')})")
            await asyncio.sleep(0.5)

    async def _wait_until_dropped(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while [i async for i in await self._chunks.list_search_indexes(VECTOR_INDEX)]:
            if time.monotonic() > deadline:
                raise StoreError(f"the old policy search index wasn't removed after {timeout_s:.0f}s")
            await asyncio.sleep(0.5)

    # -- writes -------------------------------------------------------------

    async def replace_policy(self, document: PolicyDocument, chunks: list[PolicyChunk]) -> None:
        """Swap a policy's document and chunks in one transaction.

        Search results are read back from the collection, so once this commits
        no query can return old and new passages together, even while the
        search index is still catching up.
        """
        doc = document.model_dump(mode="json")
        chunk_docs = [c.model_dump(mode="json") for c in chunks]

        async def swap(session: Any) -> None:
            await self._chunks.delete_many({"policy_id": document.policy_id}, session=session)
            if chunk_docs:
                await self._chunks.insert_many(chunk_docs, session=session)
            await self._policies.replace_one({"_id": document.policy_id}, doc, upsert=True, session=session)

        try:
            with pymongo.timeout(TRANSACTION_TIMEOUT_S):
                async with self._client.start_session() as session:
                    await session.with_transaction(swap)
        except PyMongoError as exc:
            raise StoreError(f"couldn't save policy '{document.policy_id}': {exc}") from exc

    async def delete_policy(self, policy_id: str) -> bool:
        async def remove(session: Any) -> int:
            await self._chunks.delete_many({"policy_id": policy_id}, session=session)
            return (await self._policies.delete_one({"_id": policy_id}, session=session)).deleted_count

        try:
            with pymongo.timeout(TRANSACTION_TIMEOUT_S):
                async with self._client.start_session() as session:
                    return bool(await session.with_transaction(remove))
        except PyMongoError as exc:
            raise StoreError(f"couldn't delete policy '{policy_id}': {exc}") from exc

    # -- reads --------------------------------------------------------------

    async def get_policy(self, policy_id: str) -> PolicyDocument | None:
        try:
            doc = await self._policies.find_one({"_id": policy_id}, {"_id": 0})
        except PyMongoError as exc:
            raise StoreError(f"couldn't read policy '{policy_id}': {exc}") from exc
        return None if doc is None else PolicyDocument.model_validate(doc)

    async def list_policies(self) -> list[PolicyDocument]:
        try:
            docs = [d async for d in self._policies.find({}, {"_id": 0}).sort("policy_id")]
        except PyMongoError as exc:
            raise StoreError(f"couldn't list policies: {exc}") from exc
        return [PolicyDocument.model_validate(d) for d in docs]

    async def vector_search(
        self, vector: list[float], filter: dict[str, Any], *, limit: int, num_candidates: int
    ) -> list[PolicyHit]:
        if self._ready_for is None:
            raise StoreError("policy search isn't set up; call ensure_ready() at startup")
        if len(vector) != self._ready_for[0]:
            raise StoreError(f"query vector has {len(vector)} dimensions, the index expects {self._ready_for[0]}")
        pipeline = [
            {"$vectorSearch": {
                "index": VECTOR_INDEX, "path": "embedding", "queryVector": vector,
                "numCandidates": num_candidates, "limit": limit, "filter": filter,
            }},
            # $set then $unset: a $project can't mix an included score with excluded fields.
            {"$set": {"score": {"$meta": "vectorSearchScore"}}},
            {"$unset": ["_id", "embedding", "audience", "embedding_model", "chunk_index"]},
        ]
        try:
            return [PolicyHit.model_validate(d) async for d in await self._chunks.aggregate(pipeline)]
        except PyMongoError as exc:
            raise StoreError(f"policy search failed: {exc}") from exc


def _normalise(definition: Any) -> Any:
    """Compare index definitions ignoring field order (MongoDB may return them reordered)."""
    if not isinstance(definition, dict):
        return None
    fields = definition.get("fields") or []
    return sorted((sorted(f.items()) for f in fields if isinstance(f, dict)), key=repr)
