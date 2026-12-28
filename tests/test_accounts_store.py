"""The account store contract against the in-memory fake, plus how the MongoDB store reports
failures (offline). The contract runs against MongoDB in test_integration_accounts_store.py."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from accounts_helpers import NOW, InMemoryAccountStore, make_account
from accounts_store_contract import AccountStoreContract
from pymongo.errors import ConnectionFailure, DuplicateKeyError

from onboarding_agent.accounts.store import AccountExistsError, AccountStoreError, MongoAccountStore, SignInRecord


class TestInMemoryAccountStore(AccountStoreContract):
    @pytest.fixture
    def store(self):
        return InMemoryAccountStore()


def mongo_store(**methods) -> MongoAccountStore:
    collection = MagicMock(**methods)
    return MongoAccountStore({"accounts": collection})


@pytest.mark.parametrize("method, call", [
    ("create_index", lambda s: s.ensure_ready()),
    ("insert_one", lambda s: s.insert(make_account())),
    ("find_one", lambda s: s.get("a")),
    ("find_one", lambda s: s.find_for_sign_in("priya.shah@larkspur.example")),
    ("update_one", lambda s: s.set_invite("a", "secret-token", NOW)),
    ("find_one_and_update", lambda s: s.use_invite("secret-token", "secret-hash", NOW)),
])
async def test_an_outage_is_a_store_error_not_a_missing_account(method, call):
    store = mongo_store(**{method: AsyncMock(side_effect=ConnectionFailure("down"))})
    with pytest.raises(AccountStoreError) as caught:
        await call(store)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("details, named", [
    ({"keyPattern": {"email": 1}}, "priya.shah@larkspur.example"),
    ({"keyPattern": {"employee_id": 1}}, "HR-EMP-00001"),
    (None, "priya.shah@larkspur.example"),  # an unexplained clash still gets a readable message
])
async def test_a_clash_names_what_clashed(details, named):
    store = mongo_store(insert_one=AsyncMock(side_effect=DuplicateKeyError("dup", details=details)))
    with pytest.raises(AccountExistsError, match=named):
        await store.insert(make_account())


def test_the_hash_stays_out_of_logs():
    assert "secret-hash" not in repr(SignInRecord(account=make_account(), password_hash="secret-hash"))
