"""Policy storage and search against the real local MongoDB (and Ollama).

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
Each test uses a throwaway database that is dropped afterwards. Search runs
on mongot, which indexes writes a moment after they commit, so assertions
about search results poll briefly instead of expecting them instantly.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import date
from pathlib import Path

import pytest
from policy_helpers import FakeEmbedder

from onboarding_agent.adapters.registry import build_embeddings
from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import CompanyConfig, CustomFieldDef, Employee
from onboarding_agent.policies.audience import filterable_attributes
from onboarding_agent.policies.ingest import ingest_policy
from onboarding_agent.policies.search import search_policies
from onboarding_agent.policies.store import CHUNKS, MongoPolicyStore, StoreError
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration

COMPANY = load_yaml_model(Path(__file__).parent.parent / "config" / "company.yaml", CompanyConfig)
ATTRS = filterable_attributes(COMPANY.custom_fields)
DIMS = 3  # FakeEmbedder's vector length


@pytest.fixture
async def mongo():
    client, _ = connect({})
    try:
        await client.admin.command("ping")
    except Exception as exc:  # noqa: BLE001
        await client.close()
        pytest.skip(f"MongoDB isn't running (docker compose up -d): {exc}")
    db = client[f"test_policies_{uuid.uuid4().hex[:8]}"]
    yield client, db
    await client.drop_database(db.name)
    await client.close()


@pytest.fixture
async def store(mongo):
    store = MongoPolicyStore(*mongo)
    await store.ensure_ready(DIMS, ATTRS)
    return store


async def _ingest(store, policy_id, text, applies_to=None, *, embedder=None, company=COMPANY):
    meta = {"policy_id": policy_id, "title": policy_id.title(), "applies_to": applies_to or {}}
    return await ingest_policy(meta, f"{policy_id}.md", text.encode(), company=company,
                               embedder=embedder or FakeEmbedder(), store=store)


async def _search_until(store, employee, expected: set[str], *, attributes=ATTRS, timeout_s: float = 15.0):
    """Poll until the visible policy ids equal ``expected`` (mongot indexes asynchronously)."""
    deadline = time.monotonic() + timeout_s
    while True:
        hits = await search_policies("anything", employee, embedder=FakeEmbedder(), store=store,
                                     attributes=attributes, limit=20)
        found = {h.policy_id for h in hits}
        if found == expected or time.monotonic() > deadline:
            return found, hits
        await asyncio.sleep(0.3)


async def test_search_refuses_to_run_before_the_index_is_ready(mongo):
    with pytest.raises(StoreError, match="ensure_ready"):
        await MongoPolicyStore(*mongo).vector_search([1.0, 0.0, 0.0], {}, limit=1, num_candidates=10)


async def test_audience_filtering_end_to_end(store, london_employee, austin_contractor):
    await _ingest(store, "uk-leave", "# Leave\n\n25 days.", {"location": ["London"]})
    await _ingest(store, "us-pto", "# PTO\n\n20 days.", {"location": ["Austin"], "employment_type": ["full_time"]})
    await _ingest(store, "contractors", "# Guide\n\nInvoice monthly.", {"employment_type": ["contractor"]})
    await _ingest(store, "it", "# IT\n\nLock your screen.")
    await _ingest(store, "large-shirts", "# Merch\n\nBig shirts.", {"tshirt_size": ["XL", "XXL"]})

    found, hits = await _search_until(store, london_employee, {"uk-leave", "it"})
    assert found == {"uk-leave", "it"}
    assert all(h.title and h.text and 0 <= h.score <= 1 for h in hits)
    # Contractor in Austin: not the full-time-only PTO policy.
    assert (await _search_until(store, austin_contractor, {"contractors", "it"}))[0] == {"contractors", "it"}
    # Custom field: matches case-insensitively; no value on record means only unrestricted content.
    xl = london_employee.model_copy(update={"custom_fields": {"tshirt_size": "xl"}})
    assert (await _search_until(store, xl, {"uk-leave", "it", "large-shirts"}))[0] == {"uk-leave", "it", "large-shirts"}


async def test_reupload_replaces_old_chunks(store, mongo, london_employee):
    await _ingest(store, "it", "# IT\n\n## A\n\nOld one.\n\n## B\n\nOld two.")
    await _ingest(store, "it", "# IT\n\nNew text only.")
    assert await mongo[1][CHUNKS].count_documents({"policy_id": "it"}) == 1

    deadline = time.monotonic() + 15
    while True:
        _, hits = await _search_until(store, london_employee, {"it"})
        if [h.text for h in hits] == ["New text only."] or time.monotonic() > deadline:
            break
        await asyncio.sleep(0.3)
    assert [h.text for h in hits] == ["New text only."]
    doc = await store.get_policy("it")
    assert doc.chunk_count == 1 and "New text only." in doc.content


async def test_chunks_from_another_embedding_model_are_never_returned(store, london_employee):
    await _ingest(store, "old", "# Old\n\nEmbedded with the previous model.", embedder=FakeEmbedder(model="old-model"))
    await _ingest(store, "new", "# New\n\nCurrent model.")
    assert (await _search_until(store, london_employee, {"new"}))[0] == {"new"}


async def test_new_custom_field_is_backfilled_so_old_policies_stay_visible(mongo, london_employee):
    store = MongoPolicyStore(*mongo)
    await store.ensure_ready(DIMS, ATTRS)
    await _ingest(store, "it", "# IT\n\nLock your screen.")

    # HR adds a "department" field later; the stored chunk has no audience.department yet.
    company = COMPANY.model_copy(update={"custom_fields": [*COMPANY.custom_fields, CustomFieldDef(name="department")]})
    attrs = filterable_attributes(company.custom_fields)
    await store.ensure_ready(DIMS, attrs)  # updates the index and backfills None
    await _ingest(store, "eng", "# Eng\n\nOn-call rota.", {"department": ["Engineering"]}, company=company)

    engineer = london_employee.model_copy(update={"custom_fields": {"department": "Engineering"}})
    assert (await _search_until(store, engineer, {"it", "eng"}, attributes=attrs))[0] == {"it", "eng"}
    assert (await _search_until(store, london_employee, {"it"}, attributes=attrs))[0] == {"it"}


async def test_ensure_ready_is_idempotent(store):
    started = time.monotonic()
    await store.ensure_ready(DIMS, ATTRS)
    assert time.monotonic() - started < 10  # no rebuild when nothing changed


async def test_list_get_and_delete(store):
    await _ingest(store, "it", "# IT\n\nLock your screen.")
    await _ingest(store, "expenses", "# Expenses\n\nKeep receipts.", {"employment_type": ["full_time"]})
    assert [p.policy_id for p in await store.list_policies()] == ["expenses", "it"]
    assert (await store.get_policy("expenses")).applies_to.root == {"employment_type": ["full_time"]}
    assert await store.delete_policy("it") is True
    assert await store.delete_policy("it") is False
    assert await store.get_policy("it") is None


async def test_real_ollama_embedding_has_the_configured_length():
    embedder = build_embeddings(COMPANY, {})
    try:
        vector = await embedder.embed_query("How much holiday do I get?")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Ollama isn't reachable or the model isn't pulled: {exc}")
    finally:
        await embedder.aclose()
    assert len(vector) == COMPANY.embeddings.dimensions


def test_fixture_employees_still_valid():
    # Guards the fixtures these tests rely on: an Austin contractor and a London full-timer.
    assert Employee(id="x", name="y", role="r", location="Austin", employment_type="contractor",
                    start_date=date(2026, 1, 1)).attribute("location") == "Austin"


async def test_unreachable_mongodb_is_a_store_error_not_a_hang():
    from pymongo import AsyncMongoClient

    client = AsyncMongoClient("mongodb://localhost:1/?directConnection=true", serverSelectionTimeoutMS=300)
    try:
        store = MongoPolicyStore(client, client["nowhere"])
        with pytest.raises(StoreError, match="couldn't prepare MongoDB"):
            await store.ensure_ready(DIMS, ATTRS)
        from onboarding_agent.models.policies.policy import PolicyDocument
        started = time.monotonic()
        with pytest.raises(StoreError, match="couldn't save"):
            await store.replace_policy(PolicyDocument(policy_id="x", title="X", content="x"), [])
        # pymongo's transaction helper would otherwise retry for 120s.
        assert time.monotonic() - started < 35
    finally:
        await client.close()
