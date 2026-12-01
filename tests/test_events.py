from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from onboarding_agent.models import Actor, ActorKind, DataOwner, DomainEvent, EventType, ProgressionConfig
from onboarding_agent.models.core.events import TASK_EVENTS

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
HR = Actor(kind=ActorKind.HR, id="hr-anna")


def _event(**overrides) -> DomainEvent:
    base = {"type": "task_completed", "employee_id": "EMP-001", "task_id": "laptop-setup", "actor": HR, "at": NOW}
    return DomainEvent.model_validate(base | overrides)


def test_event_round_trips_through_storage_shape():
    event = _event(data={"via": "hr"})
    stored = event.model_dump(mode="json")  # what MongoDB would hold
    assert DomainEvent.model_validate(stored) == event
    assert stored["type"] == "task_completed"
    assert stored["actor"] == {"kind": "hr", "id": "hr-anna"}


def test_each_event_gets_its_own_id():
    assert _event().id != _event().id


def test_events_are_org_owned_and_immutable():
    assert DomainEvent.__data_owner__ is DataOwner.ORG
    with pytest.raises(ValidationError, match="frozen"):
        _event().task_id = "something-else"


def test_unknown_event_type_is_rejected():
    with pytest.raises(ValidationError, match="type"):
        _event(type="task_complete")


def test_naive_timestamp_is_rejected():
    # Without a timezone, events from London and Austin couldn't be ordered reliably.
    with pytest.raises(ValidationError, match="timezone"):
        _event(at=datetime(2027, 1, 4, 9, 0))


def test_task_events_need_a_task_id():
    with pytest.raises(ValidationError, match="needs a task_id"):
        _event(task_id=None)


@pytest.mark.parametrize("event_type", ["plan_created", "plan_rescheduled", "onboarding_completed"])
def test_plan_events_take_no_task_id(event_type):
    with pytest.raises(ValidationError, match="takes no task_id"):
        _event(type=event_type)
    assert _event(type=event_type, task_id=None).task_id is None


def test_task_event_set_matches_the_catalog():
    assert TASK_EVENTS == {t for t in EventType if t.name.startswith("TASK_")}


def test_actor_without_id_is_allowed_but_not_empty_id():
    assert Actor(kind=ActorKind.SYSTEM).id is None
    with pytest.raises(ValidationError):
        Actor(kind=ActorKind.HR, id="")
    with pytest.raises(ValidationError):
        Actor(kind="manager")


def test_xp_rule_with_misspelled_event_type_fails_to_load():
    with pytest.raises(ValidationError, match="task_complete"):
        ProgressionConfig.model_validate({"xp_rules": [{"event_type": "task_complete", "xp": 50}]})
