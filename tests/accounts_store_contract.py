"""What every AccountStore must do. Subclassed by a test file per store, which provides
a ``store`` fixture (in-memory fake, or MongoDB for the opt-in integration run)."""

from __future__ import annotations

import pytest
from accounts_helpers import make_account

from onboarding_agent.accounts.store import AccountExistsError, AccountNotFoundError
from onboarding_agent.models.accounts.account import Role


class AccountStoreContract:
    async def test_saved_account_reads_back_identical(self, store):
        account = make_account(roles=(Role.HR, Role.EMPLOYEE))
        await store.insert(account)
        assert await store.get(account.id) == account

    async def test_unknown_account_is_none(self, store):
        assert await store.get("nope") is None
        assert await store.find_for_sign_in("nobody@larkspur.example") is None

    async def test_found_by_email_however_it_is_typed(self, store):
        account = make_account()
        await store.insert(account)
        found = await store.find_for_sign_in("  Priya.Shah@Larkspur.example ")
        assert found.account == account
        assert found.password_hash is None  # not set yet

    async def test_text_that_is_not_an_email_finds_nobody(self, store):
        assert await store.find_for_sign_in("not an email") is None

    async def test_same_email_is_refused(self, store):
        first = make_account()
        await store.insert(first)
        with pytest.raises(AccountExistsError, match="priya.shah@larkspur.example"):
            await store.insert(make_account(email="PRIYA.SHAH@larkspur.example", employee_id="HR-EMP-00002"))
        assert (await store.find_for_sign_in(first.email)).account == first

    async def test_second_account_for_the_same_employee_is_refused(self, store):
        await store.insert(make_account())
        with pytest.raises(AccountExistsError, match="HR-EMP-00001"):
            await store.insert(make_account(email="other@larkspur.example"))

    async def test_several_hr_users_without_an_employee_record(self, store):
        for name in ("anna", "ben"):
            await store.insert(make_account(email=f"{name}@larkspur.example", roles=(Role.HR,), employee_id=None))
        assert (await store.find_for_sign_in("ben@larkspur.example")).account.employee_id is None

    async def test_password_hash_is_saved_and_replaced(self, store):
        account = make_account()
        await store.insert(account)
        assert await store.set_password_hash(account.id, "first") == account
        await store.set_password_hash(account.id, "second")
        assert (await store.find_for_sign_in(account.email)).password_hash == "second"

    async def test_changing_an_unknown_account_is_refused(self, store):
        with pytest.raises(AccountNotFoundError):
            await store.set_password_hash("nope", "hash")
