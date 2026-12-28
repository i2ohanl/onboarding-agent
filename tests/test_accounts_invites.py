from datetime import timedelta

import pytest
from accounts_helpers import NOW, InMemoryAccountStore
from onboarding_helpers import FakeHR

from onboarding_agent.accounts.invites import INVITE_LIFETIME, InviteError, InviteService
from onboarding_agent.accounts.passwords import PasswordRejected, verify_password
from onboarding_agent.accounts.store import AccountExistsError
from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.models.accounts.account import Role

GOOD = "correct horse battery"


class Clock:
    now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store():
    return InMemoryAccountStore()


@pytest.fixture
def hr(london_employee, austin_contractor):
    return FakeHR(london_employee, austin_contractor)


@pytest.fixture
def invites(store, hr, clock):
    return InviteService(store, hr, clock)


async def test_an_employee_is_invited_at_their_work_email_and_sets_a_password(invites, store):
    invite = await invites.invite_employee("HR-EMP-00001")
    assert invite.account.email == "priya@larkspur.example"
    assert invite.account.roles == (Role.EMPLOYEE,) and invite.account.employee_id == "HR-EMP-00001"
    assert await invites.accept(invite.token, GOOD) == invite.account
    assert await verify_password(GOOD, (await store.find_for_sign_in("priya@larkspur.example")).password_hash)


async def test_an_employee_without_an_email_needs_one_given(invites):
    with pytest.raises(InviteError, match="Sam Ortega has no email"):
        await invites.invite_employee("HR-EMP-00003")
    invite = await invites.invite_employee("HR-EMP-00003", "sam@larkspur.example")
    assert invite.account.email == "sam@larkspur.example"


async def test_an_unknown_employee_is_refused(invites, store):
    with pytest.raises(InviteError, match="no employee HR-EMP-99999"):
        await invites.invite_employee("HR-EMP-99999")
    assert not store.accounts


async def test_an_hr_outage_creates_nothing(invites, store, hr):
    hr.down = True
    with pytest.raises(AdapterError):
        await invites.invite_employee("HR-EMP-00001")
    assert not store.accounts


async def test_an_hr_user_needs_no_employee_record(invites):
    account = (await invites.invite_hr("Anna@larkspur.example")).account
    assert account.roles == (Role.HR,) and account.employee_id is None


async def test_a_bad_email_is_explained(invites):
    with pytest.raises(InviteError, match="Can't invite anna: that isn't a valid email address"):
        await invites.invite_hr("anna")


async def test_inviting_someone_twice_is_refused(invites):
    await invites.invite_employee("HR-EMP-00001")
    with pytest.raises(AccountExistsError):
        await invites.invite_employee("HR-EMP-00001")


async def test_a_code_works_once(invites):
    invite = await invites.invite_hr("anna@larkspur.example")
    await invites.accept(invite.token, GOOD)
    with pytest.raises(InviteError, match="already used"):
        await invites.accept(invite.token, "another good password")


async def test_a_code_expires(invites, clock):
    invite = await invites.invite_hr("anna@larkspur.example")
    clock.now = NOW + INVITE_LIFETIME - timedelta(seconds=1)
    with pytest.raises(PasswordRejected):
        await invites.accept(invite.token, "short")  # doesn't use up the code
    clock.now = NOW + INVITE_LIFETIME
    with pytest.raises(InviteError, match="expired"):
        await invites.accept(invite.token, GOOD)


async def test_a_rejected_password_can_be_tried_again(invites):
    invite = await invites.invite_hr("anna@larkspur.example")
    with pytest.raises(PasswordRejected):
        await invites.accept(invite.token, "short")
    await invites.accept(invite.token, GOOD)


async def test_renewing_replaces_the_code_and_the_forgotten_password(invites, store):
    first = await invites.invite_hr("anna@larkspur.example")
    second = await invites.renew("anna@larkspur.example")
    with pytest.raises(InviteError):
        await invites.accept(first.token, GOOD)
    await invites.accept(second.token, GOOD)
    await invites.accept((await invites.renew("anna@larkspur.example")).token, "a different password")
    stored = (await store.find_for_sign_in("anna@larkspur.example")).password_hash
    assert await verify_password("a different password", stored)
    assert not await verify_password(GOOD, stored)


async def test_renewing_an_unknown_email_is_refused(invites):
    with pytest.raises(InviteError, match="no account for nobody@larkspur.example"):
        await invites.renew("nobody@larkspur.example")


async def test_the_code_stays_out_of_logs(invites):
    invite = await invites.invite_hr("anna@larkspur.example")
    assert invite.token not in repr(invite)
