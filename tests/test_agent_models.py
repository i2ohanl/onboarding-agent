"""Agent events, the action log, and the escalation contact's manual fallback."""

from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from onboarding_agent.adapters.base import ActionStatus
from onboarding_agent.models import DataOwner, EscalationContact
from onboarding_agent.models.agent.action_log import ActionDecision, ActionLogEntry
from onboarding_agent.models.agent.events import AgentEvent, Citation, ConfirmationRequest, TextChunk, TurnEnd

AT = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
EVENTS = TypeAdapter(AgentEvent)


# ---- events -----------------------------------------------------------------

def test_events_round_trip_by_type():
    """Clients (and tests) rebuild the right event from its JSON, using ``type`` alone."""
    for event in (
        TextChunk(text="You get 25 days."),
        Citation(number=1, policy_id="annual-leave-uk", label="UK Annual Leave Policy, Entitlement",
                 section=("Entitlement",)),
        ConfirmationRequest(id="c1", action="update_my_details", summary="I'll set your T-shirt size to M. OK?"),
        TurnEnd(reason="complete"),
    ):
        assert EVENTS.validate_json(event.model_dump_json()) == event


def test_interrupted_turn_needs_a_message():
    with pytest.raises(ValidationError, match="needs a message"):
        TurnEnd(reason="interrupted")
    end = TurnEnd(reason="interrupted", message="Sorry, I lost my connection. Try again?", retryable=True)
    assert end.retryable


@pytest.mark.parametrize("extra", [{"message": "hi"}, {"retryable": True}])
def test_only_an_interrupted_turn_has_a_message_or_retryable(extra):
    with pytest.raises(ValidationError, match="only an interrupted turn"):
        TurnEnd(reason="complete", **extra)


def test_events_reject_unknown_fields():
    with pytest.raises(ValidationError):
        TextChunk(text="hi", citations=[1])


def test_citation_numbers_start_at_one():
    with pytest.raises(ValidationError):
        Citation(number=0, policy_id="p", label="P")


# ---- action log -----------------------------------------------------------------

def _entry(**kw) -> ActionLogEntry:
    base = dict(employee_id="HR-EMP-00001", action="update_my_details", task_id="personal-details",
                fields=("tshirt_size",), decision=ActionDecision.CONFIRMED, status=ActionStatus.COMPLETED, at=AT)
    return ActionLogEntry(**(base | kw))


def test_action_log_is_org_owned_and_holds_no_values():
    entry = _entry()
    assert ActionLogEntry.__data_owner__ is DataOwner.ORG
    assert set(ActionLogEntry.model_fields) == {
        "id", "employee_id", "action", "task_id", "fields", "recipient", "decision", "status", "at",
    }
    assert entry.fields == ("tshirt_size",)


def test_action_log_refuses_extra_details():
    with pytest.raises(ValidationError):
        _entry(values={"tshirt_size": "M"})


@pytest.mark.parametrize("value", ["M", "Large", "vegan please"])
def test_a_value_in_place_of_a_field_name_is_refused(value):
    with pytest.raises(ValidationError):
        _entry(fields=(value,))


def test_declined_action_has_no_status():
    assert _entry(decision=ActionDecision.DECLINED, status=None).status is None
    with pytest.raises(ValidationError, match="never ran"):
        _entry(decision=ActionDecision.DECLINED)


def test_confirmed_action_needs_its_status():
    with pytest.raises(ValidationError, match="needs the status"):
        _entry(status=None)


def test_escalation_entry_records_recipient_not_topic():
    entry = _entry(action="escalate", task_id=None, fields=(), recipient="People Team",
                   status=ActionStatus.NOT_CONNECTED)
    assert (entry.recipient, entry.status) == ("People Team", ActionStatus.NOT_CONNECTED)


def test_action_log_needs_an_aware_timestamp():
    with pytest.raises(ValidationError):
        _entry(at=datetime(2026, 12, 2, 10, 0))


# ---- escalation contact ------------------------------------------------------------

def test_manual_contact_defaults_to_a_sentence_from_name_and_email():
    contact = EscalationContact(name="People Team", email="people@acme.example")
    assert contact.how_to_reach == "You can email the People Team directly at people@acme.example."


def test_manual_contact_from_config_wins():
    contact = EscalationContact(name="HR", email="hr@acme.example", manual_contact="Visit the HR desk on floor 2.")
    assert contact.how_to_reach == "Visit the HR desk on floor 2."


@pytest.mark.parametrize("email", ["people", "people@", "@acme.example", "people @acme.example"])
def test_escalation_email_must_look_like_an_address(email):
    """It's the address escalations are sent to: a typo must fail when HR saves, not when someone needs help."""
    with pytest.raises(ValidationError):
        EscalationContact(name="People Team", email=email)


def test_overlong_manual_contact_is_refused():
    with pytest.raises(ValidationError):
        EscalationContact(name="HR", email="hr@acme.example", manual_contact="x" * 501)
