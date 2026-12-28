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
from onboarding_agent.onboarding import cli
from onboarding_agent.onboarding.service import OnboardingService

ROOT = Path(__file__).parent.parent
BLUEPRINT = load_yaml_model(ROOT / "config" / "blueprint.yaml", Blueprint)


@pytest.fixture
def hr(london_employee):
    return FakeHR(london_employee)


@pytest.fixture
def run(monkeypatch, hr, capsys):
    """Run the CLI against fakes; returns (exit code, stdout, stderr)."""
    store, desk = InMemoryPlanStore(), FakeTicketing()

    @asynccontextmanager
    async def fake_open(config_dir):
        yield OnboardingService(
            blueprint=BLUEPRINT, hr=hr, ticketing=desk, store=store, timezone="Europe/London",
            clock=lambda: datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
        )

    monkeypatch.setattr(cli, "open_service", fake_open)

    def run(*argv: str) -> tuple[int, str, str]:
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


def test_create_then_show(run):
    code, out, _ = run("create", "HR-EMP-00001")
    assert code == 0 and "created a plan with 9 tasks" in out
    code, out, _ = run("show", "HR-EMP-00001")
    assert code == 0
    assert "HR-EMP-00001 · starts Tue 01 Dec 2026 · today 02 Dec · 0/9 done" in out
    assert "laptop-setup" in out and "with IT Service Desk (ticket IT-1)" in out
    assert "blocked: waiting on First 1:1 with your manager" in out
    assert "OVERDUE" in out  # welcome chat was due on the start date


def test_complete_as_employee_and_again_as_hr(run):
    run("create", "HR-EMP-00001")
    code, out, _ = run("complete", "HR-EMP-00001", "welcome-chat", "--as", "employee")
    assert code == 0 and out.strip() == "✓ Meet your onboarding agent: done"
    code, out, _ = run("complete", "HR-EMP-00001", "welcome-chat", "--hr-id", "hr-anna")
    assert code == 0 and "was already done (employee HR-EMP-00001)" in out


def test_skip_records_the_hr_user(run):
    run("create", "HR-EMP-00001")
    run("skip", "HR-EMP-00001", "read-handbook", "--hr-id", "hr-anna")
    _, out, _ = run("show", "HR-EMP-00001")
    assert "skipped (hr hr-anna)" in out


def test_events_and_list(run):
    run("create", "HR-EMP-00001")
    _, out, _ = run("events", "HR-EMP-00001")
    assert "plan_created" in out and "task_handed_off" in out and "ticket_id=IT-1" in out
    _, out, _ = run("list")
    assert out.startswith("HR-EMP-00001") and "0/9 done" in out


@pytest.mark.parametrize("argv,message", [
    (("show", "HR-EMP-00001"), "has no onboarding plan (create one with: create HR-EMP-00001)"),
    (("create", "HR-EMP-99999"), "I can't find HR-EMP-99999 in the HR system."),
    (("complete", "HR-EMP-00001", "welcome-chat"), "HR-EMP-00001 has no onboarding plan."),
])
def test_errors_are_one_readable_line(run, argv, message):
    code, _, err = run(*argv)
    assert code == 1 and err.strip().startswith("✗") and message in err


def test_refusal_is_shown_as_said(run):
    run("create", "HR-EMP-00001")
    code, _, err = run("complete", "HR-EMP-00001", "probation-goals", "--as", "employee")
    assert code == 1
    assert err.strip() == "✗ I can't mark 'Agree probation goals' done yet: it's waiting on 'First 1:1 with your manager'."


def test_second_create_is_refused(run):
    run("create", "HR-EMP-00001")
    code, _, err = run("create", "HR-EMP-00001")
    assert code == 1 and "already has an onboarding plan" in err


def test_hr_down_on_create_is_one_line(run, hr):
    hr.down = True
    code, _, err = run("create", "HR-EMP-00001")
    assert code == 1 and "HR system unreachable" in err


def test_hr_down_still_shows_the_plan_with_a_warning(run, hr, caplog):
    # In a real run the CLI's logging setup prints the warning as "⚠ ..."; under pytest,
    # pytest captures logging first, so check the captured record instead.
    run("create", "HR-EMP-00001")
    hr.down = True
    code, out, _ = run("show", "HR-EMP-00001")
    assert code == 0 and "0/9 done" in out
    assert "couldn't read HR-EMP-00001 from the HR system" in caplog.text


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
