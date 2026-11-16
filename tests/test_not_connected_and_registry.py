import re
from datetime import date, datetime

import pytest

from onboarding_agent.adapters.base import ActionStatus, NotConnectedError
from onboarding_agent.adapters.interfaces import EmailMessage, MeetingRequest, TicketRequest
from onboarding_agent.adapters.not_connected import (
    NotConnectedCalendar, NotConnectedEmail, NotConnectedHR, NotConnectedTicketing,
)
from onboarding_agent.adapters.registry import Adapters, build_adapters, validate_connectors
from onboarding_agent.config_loader import ConfigError
from onboarding_agent.models import CompanyConfig


async def test_stub_writes_explain_what_the_agent_wanted():
    r = await NotConnectedEmail().send_email(EmailMessage(to=["it@x.example"], subject="Laptop", body="..."))
    assert r.status is ActionStatus.NOT_CONNECTED
    assert r.message == ("I wanted to send an email to it@x.example about \"Laptop\", "
                         "but I don't have access to email yet.")

    r = await NotConnectedCalendar().schedule_meeting(
        MeetingRequest(title="Intro", attendees=["a@x.example"], start=datetime(2026, 12, 1, 10, 0)))
    assert "schedule \"Intro\" for Tuesday 1 December at 10:00" in r.message

    r = await NotConnectedTicketing().create_ticket(TicketRequest(summary="New laptop"))
    assert r.status is ActionStatus.NOT_CONNECTED and "New laptop" in r.message

    r = await NotConnectedHR().update_employee("e1", {"tshirt_size": "M"})
    assert r.status is ActionStatus.NOT_CONNECTED and "update tshirt size" in r.message


async def test_stub_reads_raise():
    with pytest.raises(NotConnectedError, match="leave balance"):
        await NotConnectedHR().get_leave_balances("e1", date(2026, 1, 1))


def _cfg(**connectors) -> CompanyConfig:
    return CompanyConfig.model_validate({
        "company_name": "Acme",
        "escalation": {"name": "HR", "email": "hr@acme.example"},
        "avatars": {"ada": "/a.png"},
        "persona": {"name": "Ada", "avatar": "ada", "tone": "warm"},
        "connectors": connectors,
    })


ENV = {"ANTHROPIC_API_KEY": "a", "FRAPPE_API_KEY": "k", "FRAPPE_API_SECRET": "s"}
FRAPPE = {"enabled": True, "adapter": "frappe", "settings": {"base_url": "http://f"},
          "credentials_env": {"api_key": "FRAPPE_API_KEY", "api_secret": "FRAPPE_API_SECRET"}}


async def test_disabled_connectors_get_stubs():
    adapters = build_adapters(_cfg(), ENV)
    assert isinstance(adapters.hr, NotConnectedHR)
    assert isinstance(adapters.ticketing, NotConnectedTicketing)
    await adapters.aclose()


async def test_enabled_frappe_is_built():
    adapters = build_adapters(_cfg(hr=FRAPPE), ENV)
    # Wrapped so custom fields come out typed, whichever HR system is behind it.
    assert type(adapters.hr).__name__ == "CoercingHRProvider"
    assert type(adapters.hr.inner).__name__ == "FrappeHRProvider"
    await adapters.aclose()


def test_unknown_adapter_and_missing_credentials():
    with pytest.raises(ConfigError, match="unknown adapter 'jira'"):
        build_adapters(_cfg(ticketing={"enabled": True, "adapter": "jira"}), ENV)
    with pytest.raises(ConfigError, match="FRAPPE_API_SECRET"):
        build_adapters(_cfg(hr=FRAPPE), {"ANTHROPIC_API_KEY": "a", "FRAPPE_API_KEY": "k"})
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        build_adapters(_cfg(), {})


def test_validate_connectors_needs_no_secrets():
    assert validate_connectors(_cfg(hr=FRAPPE)) == []  # no env passed at all

    typo = FRAPPE | {"settings": {"base_url": "http://f", "value_map": {"employment_typ": {"Full-time": "full_time"}}}}
    [problem] = validate_connectors(_cfg(hr=typo))
    assert re.search(r"(?s)connectors\.hr\.settings is invalid:.*employment_typ", problem)

    no_secret_name = FRAPPE | {"credentials_env": {"api_key": "FRAPPE_API_KEY"}}
    assert validate_connectors(_cfg(hr=no_secret_name)) == [
        "connectors.hr.credentials_env: missing key(s) ['api_secret'] for 'frappe'"
    ]


def test_validate_connectors_reports_every_problem_at_once():
    cfg = _cfg(hr=FRAPPE | {"adapter": "frapee"}, ticketing={"enabled": True, "adapter": "jira"})
    cfg.llm.credentials_env = {"key": "ANTHROPIC_API_KEY"}  # should be api_key
    problems = validate_connectors(cfg)
    assert len(problems) == 3
    assert problems[0] == "llm.credentials_env: missing key(s) ['api_key'] for 'anthropic'"
    assert "unknown adapter 'frapee'" in problems[1] and "unknown adapter 'jira'" in problems[2]


def test_misnamed_llm_credential_fails_before_anything_is_built():
    cfg = _cfg(hr=FRAPPE)
    cfg.llm.credentials_env = {"key": "ANTHROPIC_API_KEY"}
    with pytest.raises(ConfigError, match=r"llm\.credentials_env: missing key\(s\) \['api_key'\]"):
        build_adapters(cfg, ENV)


class _Closeable:
    def __init__(self, fail: bool = False):
        self.fail, self.closed = fail, False

    async def aclose(self):
        self.closed = True
        if self.fail:
            raise RuntimeError("connection already broken")


@pytest.mark.parametrize("missing", ["ANTHROPIC_API_KEY", "FRAPPE_API_KEY", "FRAPPE_API_SECRET"])
def test_a_missing_secret_means_nothing_is_built(monkeypatch, missing):
    # If secrets were read while building, a missing one would leave half-built
    # adapters (open HTTP clients) behind. Spy on every real adapter's build.
    from onboarding_agent.adapters import registry

    built = []

    def spy(name):
        def build(settings, credentials):
            built.append(name)
            raise AssertionError("must not be reached")
        return build

    monkeypatch.setitem(registry.HR_ADAPTERS, "frappe",
                        registry.AdapterSpec(registry.FrappeSettings, spy("frappe"), ("api_key", "api_secret")))
    monkeypatch.setitem(registry.LLM_ADAPTERS, "anthropic",
                        registry.AdapterSpec(None, spy("anthropic"), ("api_key",)))
    env = {k: v for k, v in ENV.items() if k != missing}
    with pytest.raises(ConfigError, match=missing):
        build_adapters(_cfg(hr=FRAPPE), env)
    assert built == []


async def test_aclose_closes_everything_even_if_one_fails():
    broken, others = _Closeable(fail=True), [_Closeable() for _ in range(4)]
    adapters = Adapters(broken, *others)
    with pytest.raises(RuntimeError, match="already broken"):
        await adapters.aclose()
    assert all(a.closed for a in others)


def test_spoken_helpers():
    from onboarding_agent.adapters.base import spoken_fields, spoken_list
    assert spoken_fields(["tshirt_size"]) == "tshirt size"
    assert spoken_fields(["tshirt_size", "visa_expiry", "has_parking"]) == "tshirt size, visa expiry and has parking"
    assert spoken_list(["S", "M", "L"], last="or") == "S, M or L"
    assert spoken_list(["Rock and roll", "Jazz"], last="or") == "Rock and roll or Jazz"
    assert spoken_list([]) == ""
