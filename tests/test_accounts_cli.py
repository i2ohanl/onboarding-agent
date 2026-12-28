"""The account commands, which live in the HR (onboarding) and employee (chat) CLIs."""

import re
from contextlib import asynccontextmanager

import pytest
from accounts_helpers import NOW, InMemoryAccountStore
from onboarding_helpers import FakeHR

from onboarding_agent.accounts.invites import InviteService
from onboarding_agent.agent import cli as chat_cli
from onboarding_agent.onboarding import cli as hr_cli


@pytest.fixture
def run(monkeypatch, capsys, london_employee):
    """Run either CLI against fakes; returns (exit code, stdout, stderr)."""
    store = InMemoryAccountStore()

    @asynccontextmanager
    async def fake_open(config_dir):
        yield InviteService(store, FakeHR(london_employee), clock=lambda: NOW)

    monkeypatch.setattr(hr_cli, "open_invites", fake_open)
    monkeypatch.setattr(chat_cli, "open_invites", fake_open)

    def run(*argv: str, password: str = "correct horse battery") -> tuple[int, str, str]:
        monkeypatch.setattr(chat_cli, "getpass", lambda prompt: password)
        cli = chat_cli if argv[0] == "--set-password" else hr_cli
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


def code_in(output: str) -> str:
    return re.search(r"code: (\S+)", output).group(1)


def test_first_hr_user_from_invite_to_password(run):
    status, out, _ = run("invite-hr", "anna@larkspur.example")
    assert status == 0 and "HR account for anna@larkspur.example" in out and "until Thu 31 Dec 09:00 UTC" in out
    status, out, _ = run("--set-password", code_in(out))
    assert status == 0 and "password set for anna@larkspur.example" in out


def test_problems_are_one_line_and_exit_1(run):
    _, out, _ = run("invite-hr", "anna@larkspur.example")
    assert run("--set-password", code_in(out), password="short") == (
        1, "", "✗ Please use at least 12 characters. A few unrelated words work well.\n")
    assert run("invite-hr", "anna")[2] == "✗ Can't invite anna: that isn't a valid email address.\n"


@pytest.mark.parametrize("argv", [[], ["HR-EMP-00001", "--set-password", "abc"]])
def test_the_chat_command_needs_an_employee_or_a_code(argv, capsys):
    with pytest.raises(SystemExit):
        chat_cli.main(argv)
    assert "give either an employee id" in capsys.readouterr().err
