"""The account store contract against the real local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
"""

import asyncio
import uuid

import pytest
from accounts_helpers import NOW, make_account
from accounts_store_contract import LATER, AccountStoreContract

from onboarding_agent.accounts.store import AccountExistsError, MongoAccountStore
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration


class TestMongoAccountStore(AccountStoreContract):
    @pytest.fixture
    async def store(self):
        client, _ = connect({})
        try:
            await client.admin.command("ping")
        except Exception as exc:  # noqa: BLE001
            await client.close()
            pytest.skip(f"MongoDB isn't running (docker compose up -d): {exc}")
        database = client[f"test_accounts_{uuid.uuid4().hex[:8]}"]
        store = MongoAccountStore(database)
        await store.ensure_ready()
        yield store
        await client.drop_database(database.name)
        await client.close()

    async def test_setup_can_run_again(self, store):
        await store.ensure_ready()

    async def test_adding_the_same_person_twice_at_once_creates_one(self, store):
        results = await asyncio.gather(*(store.insert(make_account()) for _ in range(5)), return_exceptions=True)
        assert results.count(None) == 1
        assert sum(isinstance(r, AccountExistsError) for r in results) == 4

    async def test_an_invite_used_several_times_at_once_works_once(self, store):
        account = make_account()
        await store.insert(account)
        await store.set_invite(account.id, "token", LATER)
        results = await asyncio.gather(*(store.use_invite("token", f"hash-{i}", NOW) for i in range(5)))
        assert sum(r is not None for r in results) == 1
