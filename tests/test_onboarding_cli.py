from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from accounts_helpers import NOW, InMemoryAccountStore
from onboarding_helpers import FakeHR

from onboarding_agent.accounts.invites import InviteService
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider
from onboarding_agent.adapters.providers.mongo_hr import MongoHRProvider
from onboarding_agent.adapters.registry import build_hr, build_ticketing
from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.config_loader import ConfigError, load_yaml_model
from onboarding_agent.models import CompanyConfig
from onboarding_agent.onboarding import cli

ROOT = Path(__file__).parent.parent


@pytest.fixture
def hr(london_employee):
    return FakeHR(london_employee)


@pytest.fixture
def run(capsys):
    """Run the CLI; returns (exit code, stdout, stderr)."""

    def run(*argv: str) -> tuple[int, str, str]:
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


# ---- registry: just the adapters the CLI needs ----------------------------------

async def test_build_hr_and_ticketing_need_no_llm_key(monkeypatch):
    monkeypatch.chdir(ROOT)
    company = load_yaml_model(ROOT / "config" / "company.yaml", CompanyConfig)
    hr = build_hr(company, env={})  # no ANTHROPIC_API_KEY
    assert isinstance(hr, CoercingHRProvider) and isinstance(hr.inner, MongoHRProvider)
    await hr.aclose()
    assert isinstance(build_ticketing(company, env={}), FileTicketingProvider)  # the demo desk


def test_build_hr_reports_bad_settings(monkeypatch):
    company = load_yaml_model(ROOT / "config" / "company.yaml", CompanyConfig)
    broken = company.model_copy(deep=True)
    broken.connectors.hr.settings = {"pth": "seed/employees.yaml"}
    with pytest.raises(ConfigError, match="pth"):
        build_hr(broken, env={})


def test_build_hr_needs_frappe_credentials():
    company = load_yaml_model(ROOT / "config" / "company.yaml", CompanyConfig)
    frappe = company.model_copy(deep=True)
    frappe.connectors.hr.adapter = "frappe"
    frappe.connectors.hr.settings = {"base_url": "http://frappe:8000"}
    frappe.connectors.hr.credentials_env = {"api_key": "FRAPPE_API_KEY", "api_secret": "FRAPPE_API_SECRET"}
    with pytest.raises(ConfigError, match="FRAPPE_API_KEY"):
        build_hr(frappe, env={})



def test_invite_hr_prints_a_code_or_the_problem(run, monkeypatch, hr):
    @asynccontextmanager
    async def fake_open(config_dir):
        yield InviteService(InMemoryAccountStore(), hr, clock=lambda: NOW)

    monkeypatch.setattr(cli, "open_invites", fake_open)
    code, out, _ = run("invite-hr", "anna@larkspur.example")
    assert code == 0 and "HR account for anna@larkspur.example" in out and "until Thu 31 Dec 09:00 UTC" in out
    assert run("invite-hr", "anna") == (1, "", "✗ Can't invite anna: that isn't a valid email address.\n")
