"""Conversation and action-log storage against the real local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from onboarding_agent.adapters.base import ActionStatus
from onboarding_agent.adapters.interfaces.llm import ChatMessage, TextPart, ToolCallPart, ToolResultPart
from onboarding_agent.agent.stores.action_log import MongoActionLogStore
from onboarding_agent.agent.stores.conversations import ConversationConflict, MongoConversationStore
from onboarding_agent.models.agent.action_log import ActionDecision, ActionLogEntry
from onboarding_agent.models.agent.conversation import Conversation, PendingConfirmation, PendingProposal
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=5)


@pytest.fixture
async def db():
    client, _ = connect({})
    try:
        await client.admin.command("ping")
    except Exception as exc:  # noqa: BLE001
        await client.close()
        pytest.skip(f"MongoDB isn't running (docker compose up -d): {exc}")
    database = client[f"test_agent_{uuid.uuid4().hex[:8]}"]
    yield database
    await client.drop_database(database.name)
    await client.close()


@pytest.fixture
async def conversations(db):
    store = MongoConversationStore(db)
    await store.ensure_ready()
    return store


def full_conversation(employee_id: str = "HR-EMP-00001") -> Conversation:
    c = Conversation(employee_id=employee_id, created_at=NOW, updated_at=NOW)
    c.messages = [
        ChatMessage(role="user", parts=[TextPart(text="Current information..."), TextPart(text="hi")]),
        ChatMessage(role="assistant", parts=[TextPart(text="Checking."), ToolCallPart(id="c1", name="get_my_plan", input={})],
                    provider_raw={"provider": "anthropic", "content": [{"type": "thinking", "thinking": "x", "signature": "s"}]}),
        ChatMessage(role="user", parts=[ToolResultPart(tool_call_id="c1", content="plan", is_error=False)]),
    ]
    c.citations.add(PolicyHit(policy_id="p", title="P", section=["A"], text="t", score=0.5,
                              effective_date=datetime(2026, 1, 1).date()))
    c.pending = PendingConfirmation(
        call=ToolCallPart(id="c2", name="escalate", input={"subject": "s", "summary": "q"}),
        proposal=PendingProposal(summary="OK?", details=[("To", "People Team")], recipient="People Team"),
        asked_at=NOW,
    )
    return c


async def test_round_trip_keeps_everything(conversations):
    saved = await conversations.save(full_conversation(), NOW)
    assert saved.version == 1
    loaded = await conversations.get("HR-EMP-00001", saved.id)
    assert loaded == saved


async def test_another_employee_cannot_read_it(conversations):
    saved = await conversations.save(full_conversation(), NOW)
    assert await conversations.get("HR-EMP-00002", saved.id) is None
    assert await conversations.latest("HR-EMP-00002") is None


async def test_latest_is_the_most_recently_updated(conversations):
    old = await conversations.save(full_conversation(), NOW)
    new = await conversations.save(full_conversation(), NOW)
    await conversations.save(old, LATER)  # old one touched last
    assert (await conversations.latest("HR-EMP-00001")).id == old.id != new.id


async def test_a_save_from_a_stale_copy_is_refused(conversations):
    saved = await conversations.save(full_conversation(), NOW)
    await conversations.save(saved, LATER)
    with pytest.raises(ConversationConflict):
        await conversations.save(saved, LATER)


async def test_action_log_round_trip(db):
    store = MongoActionLogStore(db)
    await store.ensure_ready()
    entry = ActionLogEntry(employee_id="HR-EMP-00001", action="update_my_details", task_id="personal-details",
                           fields=("tshirt_size",), decision=ActionDecision.CONFIRMED,
                           status=ActionStatus.COMPLETED, at=NOW)
    await store.record(entry)
    await store.record(entry.model_copy(update={"id": "other", "employee_id": "HR-EMP-00002"}))
    assert await store.list_for("HR-EMP-00001") == [entry]
