"""Plan storage against the real local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
Each test uses a throwaway database that is dropped afterwards.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

import pytest
from onboarding_store_contract import BLUEPRINT, HR, LATER, NOW, StoreContract

from onboarding_agent.onboarding.plan import build_plan, complete_task, skip_task
from onboarding_agent.onboarding.store import EVENTS, PLANS, MongoPlanStore, PlanStoreError, VersionConflict
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration


@pytest.fixture
async def mongo():
    client, _ = connect({})
    try:
        await client.admin.command("ping")
    except Exception as exc:  # noqa: BLE001
        await client.close()
        pytest.skip(f"MongoDB isn't running (docker compose up -d): {exc}")
    db = client[f"test_onboarding_{uuid.uuid4().hex[:8]}"]
    yield client, db
    await client.drop_database(db.name)
    await client.close()


@pytest.fixture
async def store(mongo):
    store = MongoPlanStore(*mongo)
    await store.ensure_ready()
    return store


class TestMongoPlanStore(StoreContract):
    pass


async def test_ensure_ready_twice_is_harmless(store):
    await store.ensure_ready()


async def test_values_are_stored_as_agreed(store, mongo, london_employee):
    plan, events = build_plan(BLUEPRINT, london_employee, HR, NOW)
    await store.insert_plan(plan, events)
    _, db = mongo
    doc = await db[PLANS].find_one({"_id": london_employee.id})
    assert doc["start_date"] == "2026-12-01"  # calendar day: text
    assert doc["tasks"][0]["due_date"] == "2026-12-01"
    assert isinstance(doc["created_at"], datetime)  # moment: native date
    assert doc["tasks"][0]["status"] == "todo"
    event = await db[EVENTS].find_one({"employee_id": london_employee.id})
    assert isinstance(event["at"], datetime) and event["type"] == "plan_created"


async def test_simultaneous_saves_one_wins_and_nothing_is_lost(store, london_employee):
    plan, events = build_plan(BLUEPRINT, london_employee, HR, NOW)
    await store.insert_plan(plan, events)
    first = complete_task(plan, "welcome-chat", HR, LATER)
    second = skip_task(plan, "read-handbook", HR, LATER)

    results = await asyncio.gather(
        store.save_plan(first[0], plan.version, first[1]),
        store.save_plan(second[0], plan.version, second[1]),
        return_exceptions=True,
    )
    conflicts = [r for r in results if isinstance(r, VersionConflict)]
    assert len(conflicts) == 1 and results.count(None) == 1
    saved = await store.get_plan(london_employee.id)
    assert saved.version == plan.version + 1
    winner = first if saved == first[0] else second
    assert [e.type for e in (await store.list_events(london_employee.id))[1:]] == [e.type for e in winner[1]]


async def test_mongodb_down_gives_a_clear_error(london_employee, monkeypatch):
    from pymongo import AsyncMongoClient

    # A save retries until TRANSACTION_TIMEOUT_S (30s) before giving up; shortened here so
    # the test is quick. Reads fail after the client's server-selection timeout.
    monkeypatch.setattr("onboarding_agent.onboarding.store.TRANSACTION_TIMEOUT_S", 1)

    client = AsyncMongoClient("mongodb://127.0.0.1:1/?directConnection=true", serverSelectionTimeoutMS=300)
    try:
        store = MongoPlanStore(client, client["nowhere"])
        with pytest.raises(PlanStoreError, match="couldn't read the plan"):
            await store.get_plan(london_employee.id)
        plan, events = build_plan(BLUEPRINT, london_employee, HR, NOW)
        with pytest.raises(PlanStoreError, match="couldn't save the plan"):
            await store.insert_plan(plan, events)
    finally:
        await client.close()
