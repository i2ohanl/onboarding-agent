import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from accounts_helpers import NOW, InMemoryAccountStore
from onboarding_helpers import FakeHR, FakeTicketing, InMemoryPlanStore

from onboarding_agent.accounts.invites import InviteService
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider
from onboarding_agent.adapters.providers.yaml_hr import YamlHRProvider
from onboarding_agent.adapters.registry import build_hr, build_ticketing
from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.config_loader import ConfigError, load_yaml_model
from onboarding_agent.models import Blueprint, CompanyConfig
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.onboarding import cli
from onboarding_agent.onboarding.service import OnboardingService

ROOT = Path(__file__).parent.parent
BLUEPRINT = load_yaml_model(ROOT / "config" / "blueprint.yaml", Blueprint)


@pytest.fixture
def hr(london_employee):
    return FakeHR(london_employee)


@pytest.fixture
def service(hr):
    return OnboardingService(
        blueprint=BLUEPRINT, hr=hr, ticketing=FakeTicketing(), store=InMemoryPlanStore(), timezone="Europe/London",
        clock=lambda: datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
    )


@pytest.fixture
def run(monkeypatch, service, capsys):
    """Run the CLI against fakes; returns (exit code, stdout, stderr)."""

    @asynccontextmanager
    async def fake_open(config_dir):
        yield service

    monkeypatch.setattr(cli, "open_service", fake_open)

    def run(*argv: str) -> tuple[int, str, str]:
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


def test_events(run, service):
    asyncio.run(service.create_plan("HR-EMP-00001", Actor(kind=ActorKind.HR, id="anna@larkspur.example")))
    code, out, _ = run("events", "HR-EMP-00001")
    assert code == 0 and "plan_created" in out and "hr anna@larkspur.example" in out
    assert "task_handed_off" in out and "ticket_id=IT-1" in out


# ---- registry: just the adapters the CLI needs ----------------------------------

def test_build_hr_and_ticketing_need_no_llm_key(monkeypatch):
    monkeypatch.chdir(ROOT)
    company = load_yaml_model(ROOT / "config" / "company.yaml", CompanyConfig)
    hr = build_hr(company, env={})  # no ANTHROPIC_API_KEY
    assert isinstance(hr, CoercingHRProvider) and isinstance(hr.inner, YamlHRProvider)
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
