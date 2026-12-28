"""The chat endpoints with a scripted model and an in-memory conversation store."""

import asyncio
import json

import httpx
import pytest
from accounts_helpers import make_account
from agent_helpers import NOW, reply
from test_agent import BOTH_FIELDS, ready_for_details, setup

from onboarding_agent.agent.stores.conversations import ConversationStoreError
from onboarding_agent.api.app import create_app
from onboarding_agent.api.chat import BUSY, NOT_SAVED, Chat
from onboarding_agent.models.accounts.account import Role


class MemoryConversations:
    """Copies on the way in and out, so an unsaved change can't look saved."""

    def __init__(self):
        self.saved = []
        self.down = False

    async def latest(self, employee_id):
        mine = [c for c in self.saved if c.employee_id == employee_id]
        return mine[-1].model_copy(deep=True) if mine else None

    async def save(self, conversation, now):
        if self.down:
            raise ConversationStoreError("mongo down")
        saved = conversation.model_copy(update={"version": conversation.version + 1}, deep=True)
        self.saved = [c for c in self.saved if c.id != saved.id] + [saved]
        return saved


class Browser:
    def __init__(self, employee, *turns):
        self.agent = setup(employee, *turns)
        self.store = MemoryConversations()
        self.chat = Chat(self.agent.agent, self.store, clock=lambda: NOW)
        app = create_app()
        app.state.chat = self.chat
        app.state.sessions["priya"] = make_account(employee_id=employee.id)
        app.state.sessions["anna"] = make_account(roles=(Role.HR,), employee_id=None)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
                                      cookies={"session": "priya"})

    async def turn(self, path, body):
        response = await self.http.post(f"/api/chat/{path}", json=body)
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
        return [json.loads(m.removeprefix("data: ")) for m in response.text.strip().split("\n\n")]

    async def history(self):
        return (await self.http.get("/api/chat")).json()


async def test_a_message_streams_the_answer_and_is_remembered(london_employee):
    b = Browser(london_employee, reply("Hello ", "Priya!"), reply("Bye!"))
    assert await b.history() == {"agent_name": "Wren", "lines": [], "pending": None}
    events = await b.turn("messages", {"text": " hi "})
    assert [e["type"] for e in events] == ["text", "text", "turn_end"] and events[-1]["reason"] == "complete"
    await b.turn("messages", {"text": "bye"})
    assert [line["text"] for line in (await b.history())["lines"]] == ["hi", "Hello Priya!", "bye", "Bye!"]


async def test_citations_arrive_as_events_and_old_answers_have_no_markers(london_employee):
    b = Browser(london_employee, reply(calls=[("search_policies", {"query": "holiday"})]), reply("25 days [P1]."))
    events = await b.turn("messages", {"text": "holiday?"})
    [citation] = [e for e in events if e["type"] == "citation"]
    assert citation["number"] == 1 and "UK Annual Leave Policy" in citation["label"]
    assert (await b.history())["lines"][-1] == {"role": "agent", "text": "25 days."}


async def test_a_confirmation_survives_a_reload_and_runs_on_yes(london_employee):
    b = Browser(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("Done!"))
    await ready_for_details(b.agent)
    events = await b.turn("messages", {"text": "M, vegetarian"})
    assert events[-1]["reason"] == "awaiting_confirmation" and not b.agent.hr.writes
    pending = (await b.history())["pending"]
    assert pending["id"] == events[-2]["id"] and pending["details"]
    events = await b.turn(f"confirmations/{pending['id']}", {"accept": True})
    assert [e["type"] for e in events] == ["action_result", "text", "turn_end"]
    assert b.agent.hr.writes and (await b.history())["pending"] is None


async def test_a_turn_finishes_and_is_saved_after_the_browser_leaves(london_employee):
    b = Browser(london_employee, reply("Hello ", "Priya!"))
    events = b.chat.run(london_employee.id, lambda c: b.agent.agent.send(c, "hi"))
    await anext(events)
    await events.aclose()
    while london_employee.id in b.chat._running:
        await asyncio.sleep(0)
    assert (await b.history())["lines"][-1]["text"] == "Hello Priya!"


async def test_one_turn_at_a_time(london_employee):
    b = Browser(london_employee, reply("Hello!"))
    let_it_finish = asyncio.Event()

    async def slow(conversation):
        await let_it_finish.wait()
        async for event in b.agent.agent.send(conversation, "hi"):
            yield event

    events = b.chat.run(london_employee.id, slow)
    for path in ("messages", "new"):
        response = await b.http.post(f"/api/chat/{path}", json={"text": "again"})
        assert response.status_code == 409 and response.json()["detail"] == BUSY
    let_it_finish.set()
    assert [e.type async for e in events] == ["text", "turn_end"]


async def test_a_failed_save_is_said_and_does_not_block_the_next_turn(london_employee):
    b = Browser(london_employee, reply("Hello!"), reply("Hello again!"))
    b.store.down = True
    assert (await b.turn("messages", {"text": "hi"}))[-1]["message"] == NOT_SAVED
    b.store.down = False
    assert (await b.turn("messages", {"text": "hi"}))[-1]["reason"] == "complete"


async def test_new_chat_starts_empty(london_employee):
    b = Browser(london_employee, reply("Hello!"))
    await b.turn("messages", {"text": "hi"})
    assert (await b.http.post("/api/chat/new")).status_code == 204
    assert (await b.history())["lines"] == []


@pytest.mark.parametrize("text", ["", "   ", "x" * 4001])
async def test_empty_and_overlong_messages_never_reach_the_agent(london_employee, text):
    b = Browser(london_employee)
    assert (await b.http.post("/api/chat/messages", json={"text": text})).status_code == 422
    assert not b.agent.llm.requests


@pytest.mark.parametrize("cookie, status", [("anna", 403), ("nobody", 401)])
async def test_only_employees_can_chat(london_employee, cookie, status):
    b = Browser(london_employee)
    b.http.cookies = {"session": cookie}
    assert (await b.http.get("/api/chat")).status_code == status
    assert (await b.http.post("/api/chat/messages", json={"text": "hi"})).status_code == status
