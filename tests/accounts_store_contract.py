"""What every AccountStore must do. Subclassed by a test file per store, which provides
a ``store`` fixture (in-memory fake, or MongoDB for the opt-in integration run)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from accounts_helpers import NOW, make_account

from onboarding_agent.accounts.store import AccountExistsError, AccountNotFoundError
from onboarding_agent.models.accounts.account import Role

LATER = NOW + timedelta(hours=1)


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

    async def test_an_invite_sets_the_password_once(self, store):
        account = make_account()
        await store.insert(account)
        await store.set_invite(account.id, "token", LATER)
        assert await store.use_invite("token", "hash", NOW) == account
        assert await store.use_invite("token", "other", NOW) is None
        found = await store.find_for_sign_in(account.email)
        assert found.account == account and found.password_hash == "hash"

    async def test_a_new_invite_replaces_the_old_one(self, store):
        account = make_account()
        await store.insert(account)
        await store.set_invite(account.id, "old", LATER)
        await store.set_invite(account.id, "new", LATER)
        assert await store.get(account.id) == account  # reads fine while an invite is waiting
        assert (await store.find_for_sign_in(account.email)).account == account
        assert await store.use_invite("old", "hash", NOW) is None
        assert await store.use_invite("new", "hash", NOW) == account

    async def test_an_expired_or_unknown_invite_changes_nothing(self, store):
        account = make_account()
        await store.insert(account)
        await store.set_invite(account.id, "token", LATER)
        assert await store.use_invite("token", "hash", LATER) is None
        assert await store.use_invite("nope", "hash", NOW) is None
        assert (await store.find_for_sign_in(account.email)).password_hash is None

    async def test_inviting_an_unknown_account_is_refused(self, store):
        with pytest.raises(AccountNotFoundError):
            await store.set_invite("nope", "token", LATER)
