"""Shared by the account tests: an in-memory AccountStore."""

from __future__ import annotations

from datetime import UTC, datetime

from onboarding_agent.accounts.store import AccountNotFoundError, SignInRecord, already_exists
from onboarding_agent.models.accounts.account import Account, Role, normalise_email

NOW = datetime(2026, 12, 28, 9, 0, 0, 123000, tzinfo=UTC)  # whole milliseconds, as MongoDB stores them


def make_account(**changes) -> Account:
    values = {"email": "priya.shah@larkspur.example", "roles": (Role.EMPLOYEE,), "employee_id": "HR-EMP-00001",
              "created_at": NOW}
    return Account(**(values | changes))


class InMemoryAccountStore:
    def __init__(self) -> None:
        self.accounts: dict[str, Account] = {}
        self.hashes: dict[str, str] = {}

    async def insert(self, account: Account) -> None:
        for other in self.accounts.values():
            if other.email == account.email:
                raise already_exists(account, by_employee=False)
            if account.employee_id is not None and other.employee_id == account.employee_id:
                raise already_exists(account, by_employee=True)
        self.accounts[account.id] = account

    async def get(self, account_id: str) -> Account | None:
        return self.accounts.get(account_id)

    async def find_for_sign_in(self, email: str) -> SignInRecord | None:
        try:
            key = normalise_email(email)
        except ValueError:
            return None
        for a in self.accounts.values():
            if a.email == key:
                return SignInRecord(account=a, password_hash=self.hashes.get(a.id))
        return None

    async def set_password_hash(self, account_id: str, password_hash: str) -> Account:
        account = self._existing(account_id)
        self.hashes[account_id] = password_hash
        return account

    def _existing(self, account_id: str) -> Account:
        if account_id not in self.accounts:
            raise AccountNotFoundError(account_id)
        return self.accounts[account_id]
