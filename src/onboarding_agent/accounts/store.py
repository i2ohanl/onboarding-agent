"""Account storage: the org-owned ``accounts`` collection.

MongoDB itself guarantees one account per email and one per employee (unique
indexes), so two HR users adding the same person at once can't create two.

The password hash sits in the same document but never in ``Account``. Only
``find_for_sign_in`` returns it.

No version numbers, unlike plans: the only change sets one field in a single
update, so there's no read-then-write to protect.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from pymongo import ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from onboarding_agent.models.accounts.account import Account, normalise_email
from onboarding_agent.models.core.common import DataOwner

ACCOUNTS = "accounts"
assert Account.__data_owner__ is DataOwner.ORG  # HR manages accounts

_HASH = "password_hash"
_ACCOUNT_ONLY = {"_id": 0, _HASH: 0}


class AccountStoreError(Exception):
    """MongoDB failed. The message is for operators, not the person signing in."""


class AccountExistsError(Exception):
    """This email or employee already has an account. The message is for HR."""


class AccountNotFoundError(Exception):
    def __init__(self, account_id: str) -> None:
        super().__init__(f"There's no account with id {account_id}.")
        self.account_id = account_id


@dataclass(frozen=True)
class SignInRecord:
    account: Account
    password_hash: str | None = field(repr=False)  # None until they've set one; kept out of logs


class AccountStore(Protocol):
    """What sign-in needs from storage (lets tests use an in-memory fake)."""

    async def insert(self, account: Account) -> None: ...

    async def get(self, account_id: str) -> Account | None: ...

    async def find_for_sign_in(self, email: str) -> SignInRecord | None: ...

    async def set_password_hash(self, account_id: str, password_hash: str) -> Account: ...


class MongoAccountStore:
    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._accounts: AsyncCollection[dict[str, Any]] = db[ACCOUNTS]

    async def ensure_ready(self) -> None:
        """Create the indexes. Safe to run at every startup."""
        try:
            await self._accounts.create_index("email", unique=True)
            # Partial: HR users without an employee record all have null here, which must not clash.
            await self._accounts.create_index(
                "employee_id", unique=True, partialFilterExpression={"employee_id": {"$type": "string"}}
            )
        except PyMongoError as exc:
            raise AccountStoreError(f"couldn't set up account storage: {exc}") from exc

    async def insert(self, account: Account) -> None:
        doc = {"_id": account.id, **account.model_dump(mode="json"), "created_at": account.created_at, _HASH: None}
        try:
            await self._accounts.insert_one(doc)
        except DuplicateKeyError as exc:
            raise already_exists(account, by_employee="employee_id" in _clashing_fields(exc)) from exc
        except PyMongoError as exc:
            raise AccountStoreError(f"couldn't save account {account.id}: {exc}") from exc

    async def get(self, account_id: str) -> Account | None:
        try:
            doc = await self._accounts.find_one({"_id": account_id}, _ACCOUNT_ONLY)
        except PyMongoError as exc:
            raise AccountStoreError(f"couldn't read account {account_id}: {exc}") from exc
        return None if doc is None else Account.model_validate(doc)

    async def find_for_sign_in(self, email: str) -> SignInRecord | None:
        try:
            key = normalise_email(email)
        except ValueError:
            return None  # not an email, so nobody has it
        try:
            doc = await self._accounts.find_one({"email": key}, {"_id": 0})
        except PyMongoError as exc:
            raise AccountStoreError(f"couldn't look up an account: {exc}") from exc
        if doc is None:
            return None
        password_hash = doc.pop(_HASH, None)
        return SignInRecord(account=Account.model_validate(doc), password_hash=password_hash)

    async def set_password_hash(self, account_id: str, password_hash: str) -> Account:
        try:
            doc = await self._accounts.find_one_and_update(
                {"_id": account_id}, {"$set": {_HASH: password_hash}},
                projection=_ACCOUNT_ONLY, return_document=ReturnDocument.AFTER,
            )
        except PyMongoError as exc:
            raise AccountStoreError(f"couldn't save the password for account {account_id}: {exc}") from exc
        if doc is None:
            raise AccountNotFoundError(account_id)
        return Account.model_validate(doc)


def already_exists(account: Account, *, by_employee: bool) -> AccountExistsError:
    who = account.employee_id if by_employee else account.email
    return AccountExistsError(f"There's already an account for {who}.")


def _clashing_fields(exc: DuplicateKeyError) -> dict[str, Any]:
    return (exc.details or {}).get("keyPattern") or {}
