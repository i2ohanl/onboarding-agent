import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from onboarding_helpers import FakeHR, InMemoryPlanStore
from pydantic import ValidationError

from onboarding_agent.adapters.base import ActionStatus, AdapterError
from onboarding_agent.adapters.interfaces.ticketing import TicketRequest
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider, FileTicketingSettings
from onboarding_agent.adapters.registry import build_ticketing
from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import Actor, ActorKind, Blueprint, CompanyConfig, EventType, TaskStatus
from onboarding_agent.onboarding.service import OnboardingService

ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
LAPTOP = TicketRequest(summary="New starter laptop: Priya Shah", description="Needed by 27 November 2026.",
                       requester_email="priya@larkspur.example", category="hardware")


def _desk(tmp_path, name="tickets.json") -> FileTicketingProvider:
    return FileTicketingProvider(FileTicketingSettings(path=str(tmp_path / name)), clock=lambda: NOW)


def _file(tmp_path, name="tickets.json") -> dict:
    return json.loads((tmp_path / name).read_text())


# ---- creating and reading -------------------------------------------------------

async def test_create_then_get(tmp_path):
    desk = _desk(tmp_path)
    result = await desk.create_ticket(LAPTOP)
    assert result.ok and result.message == "I've raised ticket DESK-1 with the service desk."
    assert result.data["ticket"] == {"id": "DESK-1", "summary": LAPTOP.summary, "status": "Open",
                                     "resolved": False, "url": None, "created_at": NOW}
    ticket = await desk.get_ticket("DESK-1")
    assert (ticket.status, ticket.resolved) == ("Open", False)


async def test_the_file_keeps_the_whole_request(tmp_path):
    await _desk(tmp_path).create_ticket(LAPTOP)
    [saved] = _file(tmp_path)["tickets"]
    assert saved["requester_email"] == "priya@larkspur.example" and saved["category"] == "hardware"
    assert saved["created_at"] == "2026-11-20T09:00:00Z" and saved["resolved_at"] is None


async def test_missing_file_is_an_empty_desk_and_its_folder_is_created(tmp_path):
    desk = FileTicketingProvider(FileTicketingSettings(path=str(tmp_path / "var" / "tickets.json")))
    assert await desk.get_ticket("DESK-1") is None
    assert await desk.list_tickets() == []
    assert (await desk.create_ticket(LAPTOP)).ok
    assert (tmp_path / "var" / "tickets.json").exists()


async def test_ids_count_up_and_survive_a_new_provider(tmp_path):
    await _desk(tmp_path).create_ticket(LAPTOP)
    result = await _desk(tmp_path).create_ticket(LAPTOP)  # e.g. the app restarted
    assert result.data["ticket"]["id"] == "DESK-2"


async def test_a_deleted_tickets_id_is_not_reused(tmp_path):
    desk = _desk(tmp_path)
    for _ in range(3):
        await desk.create_ticket(LAPTOP)
    data = _file(tmp_path)
    data["tickets"] = [t for t in data["tickets"] if t["id"] != "DESK-2"]
    (tmp_path / "tickets.json").write_text(json.dumps(data))
    assert (await desk.create_ticket(LAPTOP)).data["ticket"]["id"] == "DESK-4"


async def test_concurrent_creates_get_distinct_ids(tmp_path):
    # Separate providers, as the app and another process would be; the file lock keeps them apart.
    results = await asyncio.gather(*(_desk(tmp_path).create_ticket(LAPTOP) for _ in range(10)))
    ids = sorted(int(r.data["ticket"]["id"].split("-")[1]) for r in results)
    assert ids == list(range(1, 11))
    assert len(_file(tmp_path)["tickets"]) == 10


# ---- resolving (the IT side) ----------------------------------------------------

async def test_resolve(tmp_path):
    desk = _desk(tmp_path)
    await desk.create_ticket(LAPTOP)
    ticket, changed = await desk.resolve_ticket("DESK-1")
    assert changed and ticket.status == "Resolved" and ticket.resolved_at == NOW
    got = await desk.get_ticket("DESK-1")
    assert (got.status, got.resolved) == ("Resolved", True)


async def test_resolving_twice_is_a_no_op_and_unknown_is_none(tmp_path):
    desk = _desk(tmp_path)
    await desk.create_ticket(LAPTOP)
    await desk.resolve_ticket("DESK-1")
    _, changed = await desk.resolve_ticket("DESK-1")
    assert not changed
    assert await desk.resolve_ticket("DESK-9") is None


# ---- broken files fail loudly ---------------------------------------------------

@pytest.mark.parametrize("content", [
    "not json {",
    '{"tickets": [{"id": "DESK-1"}]}',  # missing fields
    '{"tickets": [], "extra": 1}',  # unknown key
    '{"tickets": [{"id": "DESK-1", "summary": "x", "status": "Done", "created_at": "2026-11-20T09:00:00Z"}]}',
])
async def test_a_broken_file_is_an_adapter_error_on_read(tmp_path, content):
    (tmp_path / "tickets.json").write_text(content)
    with pytest.raises(AdapterError, match="tickets file"):
        await _desk(tmp_path).get_ticket("DESK-1")
    with pytest.raises(AdapterError, match="tickets file"):
        await _desk(tmp_path).resolve_ticket("DESK-1")


async def test_duplicate_ids_are_rejected(tmp_path):
    t = {"id": "DESK-1", "summary": "x", "created_at": "2026-11-20T09:00:00Z"}
    (tmp_path / "tickets.json").write_text(json.dumps({"tickets": [t, t]}))
    with pytest.raises(AdapterError, match="duplicate ticket ids"):
        await _desk(tmp_path).get_ticket("DESK-1")


async def test_a_broken_file_fails_create_without_retry_and_is_left_alone(tmp_path):
    (tmp_path / "tickets.json").write_text("not json {")
    result = await _desk(tmp_path).create_ticket(LAPTOP)
    assert result.status is ActionStatus.FAILED and not result.retryable
    assert result.message == "I couldn't raise a ticket: the service desk's records can't be read."
    assert (tmp_path / "tickets.json").read_text() == "not json {"


async def test_a_write_error_fails_create_as_retryable(tmp_path):
    (tmp_path / "tickets.json").mkdir()  # a folder where the file should be: reading it is an OSError
    result = await _desk(tmp_path).create_ticket(LAPTOP)
    assert result.status is ActionStatus.FAILED and result.retryable
    assert result.message == "I couldn't raise a ticket with the service desk."
    with pytest.raises(AdapterError, match="can't be used"):
        await _desk(tmp_path).get_ticket("DESK-1")


async def test_a_failed_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    desk = _desk(tmp_path)
    await desk.create_ticket(LAPTOP)
    before = (tmp_path / "tickets.json").read_text()

    def boom(*_):
        raise OSError("disk full")

    monkeypatch.setattr("onboarding_agent.adapters.providers.file_ticketing.os.replace", boom)
    assert not (await desk.create_ticket(LAPTOP)).ok
    assert (tmp_path / "tickets.json").read_text() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tickets.json", "tickets.json.lock"]


# ---- config ---------------------------------------------------------------------

def test_settings_are_strict():
    with pytest.raises(ValidationError):
        FileTicketingSettings(path="var/t.json", pth="typo")
    with pytest.raises(ValidationError):
        FileTicketingSettings(path="")


def test_demo_config_builds_the_file_desk():
    company = load_yaml_model(ROOT / "config" / "company.yaml", CompanyConfig)
    desk = build_ticketing(company, env={})
    assert isinstance(desk, FileTicketingProvider)
    assert desk.settings.path == "var/demo-tickets.json"


# ---- end to end with the onboarding engine --------------------------------------

async def test_laptop_task_completes_when_it_resolves_its_ticket(tmp_path, london_employee):
    blueprint = load_yaml_model(ROOT / "config" / "blueprint.yaml", Blueprint)
    desk = _desk(tmp_path)
    service = OnboardingService(blueprint=blueprint, hr=FakeHR(london_employee), ticketing=desk,
                                store=InMemoryPlanStore(), timezone="Europe/London", clock=lambda: NOW)
    view = await service.create_plan("HR-EMP-00001", Actor(kind=ActorKind.HR, id="hr-anna"))
    assert view.task("laptop-setup").task.handoff.ticket_id == "DESK-1"

    # Still open: nothing changes on refresh.
    assert (await service.get_plan("HR-EMP-00001")).task("laptop-setup").task.status is TaskStatus.TODO

    await _desk(tmp_path).resolve_ticket("DESK-1")  # IT, in another process
    laptop = (await service.get_plan("HR-EMP-00001")).task("laptop-setup").task
    assert laptop.status is TaskStatus.DONE and laptop.status_changed_by.kind is ActorKind.SYSTEM
    assert EventType.TASK_COMPLETED in [e.type for e in await service.list_events("HR-EMP-00001")]
