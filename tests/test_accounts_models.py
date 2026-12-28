import pytest
from accounts_helpers import make_account
from pydantic import ValidationError

from onboarding_agent.models import DataOwner
from onboarding_agent.models.accounts.account import Account, Role, normalise_email


def test_accounts_are_org_owned_and_carry_no_password():
    assert Account.__data_owner__ is DataOwner.ORG
    assert not [name for name in Account.model_fields if "password" in name or "hash" in name]


def test_email_is_stored_in_one_spelling():
    assert make_account(email=" Priya.Shah@Larkspur.EXAMPLE ").email == "priya.shah@larkspur.example"


@pytest.mark.parametrize("bad", ["", "priya", "priya@", "@larkspur.example", "priya@larkspur", "a b@larkspur.example",
                                 "a@b@larkspur.example", "a@larkspur..example", "a" * 250 + "@x.example"])
def test_bad_emails_are_refused(bad):
    with pytest.raises(ValueError):
        normalise_email(bad)
    with pytest.raises(ValidationError):
        make_account(email=bad)


def test_employee_role_needs_an_employee_id():
    with pytest.raises(ValidationError, match="needs an employee_id"):
        make_account(employee_id=None)
    assert make_account(roles=(Role.HR,), employee_id=None).employee_id is None


def test_roles_must_be_known_and_not_empty():
    with pytest.raises(ValidationError):
        make_account(roles=())
    with pytest.raises(ValidationError):
        make_account(roles=("admin",))


def test_repeated_roles_collapse():
    assert make_account(roles=("hr", "employee", "hr")).roles == (Role.EMPLOYEE, Role.HR)


def test_unknown_field_is_an_error():
    with pytest.raises(ValidationError):
        make_account(is_admin=True)
