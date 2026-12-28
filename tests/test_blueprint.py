from datetime import date

import pytest
from pydantic import ValidationError

from onboarding_agent.models import Blueprint
from onboarding_agent.models.onboarding.blueprint import parse_deadline_offset


def task(id: str, **kw) -> dict:
    return {"id": id, "title": id.title(), "deadline": "start", "mode": "agent_guides"} | kw


def bp(*tasks: dict) -> Blueprint:
    return Blueprint.model_validate({"name": "Test", "tasks": list(tasks)})


@pytest.mark.parametrize("expr,days", [
    ("start", 0), ("start+3d", 3), ("start-2d", -2), ("start+2w", 14), ("START + 1d", 1),
])
def test_deadline_offsets(expr, days):
    assert parse_deadline_offset(expr) == days


@pytest.mark.parametrize("expr", ["tomorrow", "start+3", "start*2d", "start+1m", "+3d"])
def test_bad_deadlines_rejected(expr):
    with pytest.raises(ValidationError, match="invalid deadline"):
        bp(task("a", deadline=expr))


def test_resolve_deadline():
    t = bp(task("a", deadline="start-2d")).task("a")
    assert t.resolve_deadline(date(2026, 12, 1)) == date(2026, 11, 29)


def test_valid_blueprint_with_dependencies():
    b = bp(task("a"), task("b", depends_on=["a"]), task("c", depends_on=["a", "b"]))
    assert [t.id for t in b.tasks] == ["a", "b", "c"]


def test_duplicate_ids():
    with pytest.raises(ValidationError, match=r"duplicate task ids: \['a'\]"):
        bp(task("a"), task("a"))


def test_unknown_dependency():
    with pytest.raises(ValidationError, match="unknown task"):
        bp(task("a", depends_on=["ghost"]))


def test_self_dependency():
    with pytest.raises(ValidationError, match="depends on itself"):
        bp(task("a", depends_on=["a"]))


def test_cycle_is_reported_as_path():
    with pytest.raises(ValidationError, match="dependency cycle: a -> b -> c -> a"):
        bp(task("a", depends_on=["b"]), task("b", depends_on=["c"]), task("c", depends_on=["a"]))


def test_agent_does_requires_connector_action():
    with pytest.raises(ValidationError, match="requires a connector_action"):
        bp(task("a", mode="agent_does"))
    ok = bp(task("a", mode="agent_does", connector_action={"connector": "hr", "action": "update_employee"}))
    assert ok.tasks[0].connector_action.connector == "hr"


def test_human_handles_requires_owner():
    with pytest.raises(ValidationError, match="requires an owner"):
        bp(task("a", mode="human_handles"))


def test_unknown_connector_and_extra_keys_rejected():
    with pytest.raises(ValidationError, match=r"connector_action\.connector\n  Input should be 'hr'"):
        bp(task("a", mode="agent_does", connector_action={"connector": "slack", "action": "post"}))
    with pytest.raises(ValidationError, match="Extra inputs"):
        bp(task("a", dependson=["b"]))


def test_bad_mode_and_negative_xp():
    with pytest.raises(ValidationError, match=r"mode\n  Input should be 'agent_does'"):
        bp(task("a", mode="robot_does"))
    with pytest.raises(ValidationError, match=r"xp\n  Input should be greater than or equal to 0"):
        bp(task("a", xp=-5))


def test_unknown_connector_action_rejected():
    with pytest.raises(ValidationError, match="unknown action 'update_employe' for connector 'hr'"):
        bp(task("a", mode="agent_does", connector_action={"connector": "hr", "action": "update_employe"}))


def test_action_catalog_matches_the_interfaces():
    """Every listed action is a write method (returns ActionResult) on that connector's interface."""
    import inspect
    import typing

    from onboarding_agent.adapters.base import ActionResult
    from onboarding_agent.adapters.interfaces import (
        CalendarProvider, EmailProvider, HRProvider, TicketingProvider,
    )
    from onboarding_agent.models.onboarding.blueprint import CONNECTOR_ACTIONS

    interfaces = {"hr": HRProvider, "ticketing": TicketingProvider, "email": EmailProvider, "calendar": CalendarProvider}
    for connector, interface in interfaces.items():
        writes = {
            name for name, fn in inspect.getmembers(interface, inspect.isfunction)
            if typing.get_type_hints(fn).get("return") is ActionResult
        }
        writes -= {"add_employee"}  # HR's own action, never something a task may ask the agent to do
        assert set(CONNECTOR_ACTIONS[connector]) == writes, connector


def test_task_cannot_be_due_before_its_dependency():
    with pytest.raises(ValidationError, match=r"task 'b' is due at start but depends on 'a', which is due later \(start\+5d\)"):
        bp(task("a", deadline="start+5d"), task("b", depends_on=["a"]))
    bp(task("a", deadline="start+5d"), task("b", deadline="start+5d", depends_on=["a"]))  # same day is fine


def test_unknown_task_lookup_raises_key_error():
    with pytest.raises(KeyError, match="no task 'ghost'"):
        bp(task("a")).task("ghost")
