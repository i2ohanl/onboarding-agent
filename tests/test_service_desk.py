"""Service desk requests: the catalogue file, raise_service_request and get_my_requests."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from agent_helpers import WritableHR, company, make_context, service_desk
from onboarding_helpers import FakeTicketing

from onboarding_agent.adapters.base import ActionResult, ActionStatus, AdapterError
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketRequest
from onboarding_agent.adapters.not_connected import NotConnectedTicketing
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider, FileTicketingSettings
from onboarding_agent.agent.tools.base import ToolRefused, ToolSetup
from onboarding_agent.agent.tools.catalog import build_tools
from onboarding_agent.agent.tools.service_desk import MAX_LISTED, GetMyRequests, RaiseServiceRequest
from onboarding_agent.check_config import main
from onboarding_agent.config_loader import ConfigError, load_service_desk
from onboarding_agent.models.service_desk.catalog import ServiceDeskCatalog

CONFIG = Path(__file__).parent.parent / "config"
SALESFORCE = {"request_type": "application-access", "item": "Salesforce", "details": "To see client accounts"}


@pytest.fixture
def desk():
    return FakeTicketing()


@pytest.fixture
def ctx(london_employee, desk):
    return make_context(london_employee, ticketing=desk)


@pytest.fixture
def tool():
    return RaiseServiceRequest(service_desk())


async def propose(tool, raw, ctx):
    return await tool.propose(tool.parse(raw), ctx)


async def execute(tool, raw, ctx):
    return await tool.execute(tool.parse(raw), ctx)


# ---- the catalogue -------------------------------------------------------------------

def test_demo_catalogue_filters_options_by_employee(london_employee, austin_contractor):
    catalog = service_desk()
    groups = catalog.request_type("security-group-access")
    assert "Production database (read-only)" not in [o.name for o in groups.options_for(london_employee)]
    assert "Production database (read-only)" in [o.name for o in groups.options_for(austin_contractor)]
    passes = catalog.request_type("building-pass")
    assert passes.conditions.matches(london_employee) and not passes.conditions.matches(austin_contractor)


def _catalog(**type_overrides):
    request_type = {"id": "app", "name": "App", "description": "d", "item_label": "App",
                    "options": [{"name": "Slack"}]} | type_overrides
    return {"request_types": [request_type]}


@pytest.mark.parametrize("data, error", [
    (_catalog(options=[{"name": "Figma"}, {"name": "figma"}]), "more than once"),
    (_catalog(options=[]), "at least 1"),
    (_catalog(id="App Access"), "pattern"),
    (_catalog(itemlabel="App"), "Extra inputs"),  # a typo fails loudly
    (_catalog(priority="urgent"), "low"),
    ({"request_types": []}, "at least 1"),
    ({"request_types": _catalog()["request_types"] * 2}, "duplicate request type ids"),
])
def test_catalogue_mistakes_fail_loudly(data, error):
    with pytest.raises(ValueError, match=error):
        ServiceDeskCatalog.model_validate(data)


def test_no_catalogue_file_means_no_requests(tmp_path):
    assert load_service_desk(tmp_path, company()) is None


def test_catalogue_conditions_are_checked_against_company_fields(tmp_path):
    (tmp_path / "service_desk.yaml").write_text(
        "request_types:\n"
        "  - id: app\n    name: App\n    description: d\n    item_label: App\n"
        "    conditions: {department: [Sales]}\n"
        "    options:\n      - {name: Slack, conditions: {tshirt_size: [XXXL]}}\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_service_desk(tmp_path, company())
    assert "request type 'app' conditions: unknown attribute 'department'" in str(exc.value)
    assert "option 'app' → 'Slack' conditions" in str(exc.value)


def test_check_config_reports_a_broken_catalogue(tmp_path, capsys):
    for name in ("company.yaml", "blueprint.yaml"):
        (tmp_path / name).write_text((CONFIG / name).read_text())
    (tmp_path / "service_desk.yaml").write_text("request_types: []\n")
    assert main([str(tmp_path)]) == 1
    assert "service_desk.yaml" in capsys.readouterr().err


def test_tools_need_the_ticketing_connector_and_raising_needs_a_catalogue(ctx):
    with_desk = build_tools(ToolSetup(ctx.company, ctx.hr, service_desk()))
    assert {"get_my_requests", "raise_service_request"} <= set(with_desk)
    without_catalogue = build_tools(ToolSetup(ctx.company, ctx.hr))
    assert "get_my_requests" in without_catalogue and "raise_service_request" not in without_catalogue

    off = ctx.company.model_copy(deep=True)
    off.connectors.ticketing.enabled = False
    assert not {"get_my_requests", "raise_service_request"} & set(build_tools(ToolSetup(off, ctx.hr, service_desk())))


# ---- raise_service_request: input ------------------------------------------------------

def test_schema_lists_the_catalogue(tool):
    props = tool.spec().input_schema["properties"]
    assert props["request_type"]["enum"] == ["application-access", "security-group-access", "hardware-problem",
                                             "building-pass"]
    assert "Salesforce" in props["item"]["enum"] and "Pass lost" in props["item"]["enum"]
    assert "Salesforce (Customer accounts, contacts and deals)" in props["request_type"]["description"]


@pytest.mark.parametrize("raw", [
    SALESFORCE | {"item": "Netflix"},  # not in the catalogue
    SALESFORCE | {"request_type": "printer"},
    SALESFORCE | {"details": ""},
    SALESFORCE | {"requester_email": "someone@else.example"},  # the session decides who
])
def test_anything_outside_the_catalogue_is_rejected_before_asking(tool, raw):
    with pytest.raises(ToolRefused, match="isn't valid"):
        tool.parse(raw)


# ---- raise_service_request: proposing ---------------------------------------------------

async def test_proposal_describes_the_ticket_and_raises_nothing(tool, ctx, desk):
    proposal = await propose(tool, SALESFORCE, ctx)
    assert proposal.summary == "I'll raise a ticket with the IT Service Desk for access to an application: Salesforce. OK?"
    assert [(d.label, d.value) for d in proposal.details] == [
        ("Request", "Access to an application"), ("Application", "Salesforce"), ("Details", "To see client accounts")]
    assert proposal.recipient == "IT Service Desk" and proposal.task_id is None
    assert desk.requests == []


async def test_an_option_from_another_type_is_refused_with_what_is_available(tool, ctx):
    with pytest.raises(ToolRefused) as exc:
        await propose(tool, SALESFORCE | {"item": "Pass lost"}, ctx)
    assert str(exc.value) == ("Pass lost isn't something I can request for you under access to an application. "
                              "I can request: Salesforce, Tableau, GitHub, Figma or Jira.")


async def test_an_option_restricted_by_role_is_refused(tool, ctx):
    raw = {"request_type": "security-group-access", "item": "Production database (read-only)", "details": "x"}
    with pytest.raises(ToolRefused, match="I can request: VPN users or Analytics shared drive"):
        await propose(tool, raw, ctx)


async def test_a_request_type_restricted_by_location_is_refused(tool, austin_contractor):
    ctx = make_context(austin_contractor.model_copy(update={"email": "sam@larkspur.example"}),
                       hr=WritableHR(austin_contractor))
    raw = {"request_type": "building-pass", "item": "Pass lost", "details": "Lost it on the train"}
    with pytest.raises(ToolRefused, match="Building pass isn't something I can request for you"):
        await propose(tool, raw, ctx)


async def test_no_work_email_means_no_ticket(tool, austin_contractor):
    ctx = make_context(austin_contractor, hr=WritableHR(austin_contractor))
    with pytest.raises(ToolRefused, match="no work email on your HR record"):
        await propose(tool, SALESFORCE, ctx)


# ---- raise_service_request: executing ---------------------------------------------------

async def test_execute_raises_a_ticket_the_desk_can_triage(tool, ctx, desk):
    result = await execute(tool, {"request_type": "hardware-problem", "item": "Screen or display fault",
                                  "details": "Flickers when I open the lid"}, ctx)
    assert result.ok and result.message == "I've raised ticket IT-1."
    [request] = desk.requests
    assert request.summary == "Hardware problem: Screen or display fault for Priya Shah"
    assert (request.category, request.priority, request.requester_email) == ("hardware", "high", "priya@larkspur.example")
    assert request.description.startswith("Flickers when I open the lid\n\nRequested by Priya Shah (Data Analyst, London)")


async def test_execute_checks_again_and_raises_nothing_if_no_longer_allowed(tool, london_employee, desk):
    moved = make_context(london_employee.model_copy(update={"location": "Austin"}), ticketing=desk)
    result = await execute(tool, {"request_type": "building-pass", "item": "Pass lost", "details": "x"}, moved)
    assert result.status is ActionStatus.FAILED and result.message.startswith("I didn't raise the ticket:")
    assert desk.requests == []


async def test_a_failed_ticket_is_passed_on(tool, ctx, desk):
    desk.create_result = ActionResult.failed("I couldn't raise a ticket with the service desk.", retryable=True)
    result = await execute(tool, SALESFORCE, ctx)
    assert result.status is ActionStatus.FAILED and result.retryable


async def test_an_adapter_that_raises_becomes_a_retryable_failure(tool, ctx, desk):
    desk.create_raises = AdapterError("boom")
    result = await execute(tool, SALESFORCE, ctx)
    assert result.status is ActionStatus.FAILED and result.retryable
    assert result.message == "I couldn't reach the service desk, so no ticket was raised."


async def test_ticketing_switched_off_after_confirming(tool, london_employee):
    ctx = make_context(london_employee, ticketing=NotConnectedTicketing())
    result = await execute(tool, SALESFORCE, ctx)
    assert result.status is ActionStatus.NOT_CONNECTED and "the service desk" in result.message


# ---- get_my_requests --------------------------------------------------------------------

def _ticket(n: int, resolved=False, when=None) -> Ticket:
    return Ticket(id=f"IT-{n}", summary=f"Request {n}", status="Done" if resolved else "Waiting for support",
                  resolved=resolved, created_at=when)


async def test_lists_only_the_employees_own_tickets_newest_first(ctx, desk):
    for email in ("priya@larkspur.example", "sam@larkspur.example", "priya@larkspur.example"):
        await desk.create_ticket(TicketRequest(summary="x", requester_email=email))
    desk.tickets["IT-1"] = _ticket(1, resolved=True, when=datetime(2026, 12, 1, 23, 30, tzinfo=UTC))
    text = await GetMyRequests().run(None, ctx)
    assert [line.split(":")[0] for line in text.splitlines()] == ["- IT-3", "- IT-1"]
    # 23:30 UTC on 1 December is still 1 December in London
    assert '- IT-1: "Request 1", resolved (the service desk says "Done"). Raised Tuesday 1 December 2026.' in text
    assert "IT-3" in text and "still open" in text


async def test_no_tickets(ctx):
    assert await GetMyRequests().run(None, ctx) == "The service desk has no tickets for this employee."


async def test_long_lists_are_cut(ctx, desk):
    for _ in range(MAX_LISTED + 3):
        await desk.create_ticket(TicketRequest(summary="x", requester_email="priya@larkspur.example"))
    text = await GetMyRequests().run(None, ctx)
    assert text.endswith("(and 3 older tickets not shown)")


@pytest.mark.parametrize("ticketing, message", [
    (NotConnectedTicketing(), "I wanted to look up your requests, but I don't have access to the service desk yet."),
    (None, "I couldn't reach the service desk to check your tickets just now."),
])
async def test_listing_failures_are_speakable(london_employee, ticketing, message):
    if ticketing is None:
        ticketing = FakeTicketing()
        ticketing.get_raises = AdapterError("timeout")
    ctx = make_context(london_employee, ticketing=ticketing)
    with pytest.raises(ToolRefused) as exc:
        await GetMyRequests().run(None, ctx)
    assert str(exc.value) == message


async def test_listing_needs_a_work_email(austin_contractor):
    ctx = make_context(austin_contractor, hr=WritableHR(austin_contractor))
    with pytest.raises(ToolRefused, match="no work email"):
        await GetMyRequests().run(None, ctx)


# ---- the file-backed demo desk ----------------------------------------------------------

async def test_file_desk_finds_tickets_by_requester(tmp_path):
    times = iter(datetime(2026, 12, 2, 9, tzinfo=UTC) + timedelta(hours=h) for h in range(3))
    desk = FileTicketingProvider(FileTicketingSettings(path=str(tmp_path / "t.json")), clock=lambda: next(times))
    await desk.create_ticket(TicketRequest(summary="Laptop", requester_email="Priya@Larkspur.example"))
    await desk.create_ticket(TicketRequest(summary="Other", requester_email="sam@larkspur.example"))
    await desk.create_ticket(TicketRequest(summary="Salesforce", requester_email="priya@larkspur.example"))
    mine = await desk.list_tickets_for("priya@larkspur.example")
    assert [t.summary for t in mine] == ["Salesforce", "Laptop"]  # newest first, email case ignored
    assert mine[0].created_at == datetime(2026, 12, 2, 11, tzinfo=UTC)


async def test_file_desk_with_a_broken_file_raises_adapter_error(tmp_path):
    (tmp_path / "t.json").write_text("{not json")
    desk = FileTicketingProvider(FileTicketingSettings(path=str(tmp_path / "t.json")))
    with pytest.raises(AdapterError):
        await desk.list_tickets_for("priya@larkspur.example")
