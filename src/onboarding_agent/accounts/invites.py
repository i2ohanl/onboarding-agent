"""Inviting people: create their account and a one-time code to set a password with.

HR passes the code on themselves (there's no email integration). A forgotten
password is handled the same way: HR makes a new code. The pages will turn the
code into a link; it's kept out of here because each portal has its own address.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from onboarding_agent.accounts.passwords import PasswordRejected, hash_password
from onboarding_agent.accounts.store import AccountExistsError, AccountStore, AccountStoreError, MongoAccountStore
from onboarding_agent.adapters.interfaces.hr import HRProvider
from onboarding_agent.adapters.registry import build_hr
from onboarding_agent.config_loader import load_config
from onboarding_agent.models.accounts.account import Account, Role, normalise_email
from onboarding_agent.storage.mongo import connect

INVITE_LIFETIME = timedelta(hours=72)


class InviteError(Exception):
    """The invite can't be made or used. The message is for the person trying."""


# What can go wrong here with a message worth showing as is.
ACCOUNT_ERRORS = (InviteError, PasswordRejected, AccountExistsError, AccountStoreError)


@dataclass(frozen=True)
class Invite:
    account: Account
    token: str = field(repr=False)  # whoever has it can set the password; kept out of logs
    expires_at: datetime


class InviteService:
    def __init__(self, store: AccountStore, hr: HRProvider, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._store = store
        self._hr = hr
        self._clock = clock

    async def invite_employee(self, employee_id: str, email: str | None = None) -> Invite:
        """``email`` is for new hires whose HR record has none yet; it wins if both exist."""
        employee = await self._hr.get_employee(employee_id)
        if employee is None:
            raise InviteError(f"There's no employee {employee_id} in the HR system.")
        email = email or employee.email
        if not email:
            raise InviteError(f"{employee.name} has no email in the HR system. Please give one.")
        return await self._create(email, Role.EMPLOYEE, employee_id=employee.id)

    async def invite_hr(self, email: str) -> Invite:
        return await self._create(email, Role.HR)

    async def renew(self, email: str) -> Invite:
        """A new code for an existing account. Their old password works until they use it."""
        found = await self._store.find_for_sign_in(email)
        if found is None:
            raise InviteError(f"There's no account for {email}.")
        return await self._issue(found.account)

    async def accept(self, token: str, password: str) -> Account:
        """Raises PasswordRejected before touching the invite, so they can try again."""
        account = await self._store.use_invite(token, await hash_password(password), self._clock())
        if account is None:
            raise InviteError("This invite has expired or was already used. Please ask HR for a new one.")
        return account

    async def _create(self, email: str, role: Role, employee_id: str | None = None) -> Invite:
        try:
            email = normalise_email(email)
        except ValueError as exc:
            raise InviteError(f"Can't invite {email}: {exc}.") from exc
        account = Account(email=email, roles=(role,), employee_id=employee_id, created_at=self._clock())
        await self._store.insert(account)
        return await self._issue(account)

    async def _issue(self, account: Account) -> Invite:
        invite = Invite(account, token=secrets.token_hex(32), expires_at=self._clock() + INVITE_LIFETIME)
        await self._store.set_invite(account.id, invite.token, invite.expires_at)
        return invite


@asynccontextmanager
async def open_invites(config_dir: str) -> AsyncIterator[InviteService]:
    """The service built from config, for the command line; closed again afterwards."""
    company, _ = load_config(config_dir)
    hr = build_hr(company)
    client, db = connect()
    try:
        store = MongoAccountStore(db)
        await store.ensure_ready()
        yield InviteService(store, hr)
    finally:
        await hr.aclose()
        await client.close()
