"""Chat with an employee's agent in the terminal: the first client of the agent core.

    uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001
    uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001 --new
    uv run python -m onboarding_agent.agent.cli --set-password <code>

Plays the signed-in employee (there's no sign-in yet). Picks up their latest
conversation unless ``--new``. Needs MongoDB, Ollama (policy search) and
ANTHROPIC_API_KEY; HR must have created the employee's plan first
(``onboarding.cli create``) for the onboarding tools to have anything to do.

``--set-password`` uses an invite code from HR; it needs only MongoDB.

This file only renders events and reads input: everything the agent does is in
the core, so the chat API (component 7) gives the same behaviour.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from getpass import getpass
from typing import TextIO

from onboarding_agent.accounts.invites import ACCOUNT_ERRORS, open_invites
from onboarding_agent.adapters.base import ActionStatus, AdapterError
from onboarding_agent.agent.agent import MAX_MESSAGE_CHARS, Agent
from onboarding_agent.agent.stores.conversations import (
    ConversationConflict,
    ConversationStore,
    ConversationStoreError,
)
from onboarding_agent.agent.wiring import open_agent
from onboarding_agent.config_loader import ConfigError
from onboarding_agent.models.agent.citations import strip_markers
from onboarding_agent.models.agent.conversation import Conversation
from onboarding_agent.models.agent.events import (
    ActionOutcome,
    AgentEvent,
    Citation,
    ConfirmationRequest,
    TextChunk,
    TurnEnd,
)
from onboarding_agent.onboarding.store import PlanStoreError
from onboarding_agent.policies.store import StoreError

EXPECTED = (ConfigError, AdapterError, StoreError, PlanStoreError, ConversationStoreError, *ACCOUNT_ERRORS)
QUIT = {"/quit", "/exit"}
RESUME_LINES = 6  # how much of a resumed conversation to show

ReadLine = Callable[[str], Awaitable[str | None]]  # prompt -> line, or None at end of input


class TerminalRenderer:
    """Prints a turn's events. Citations show as [1] in the text and as footnotes after it."""

    def __init__(self, out: TextIO = sys.stdout) -> None:
        self._out = out
        self._footnotes: dict[int, str] = {}
        self._at_line_start = True

    def start(self, name: str) -> None:
        self._write(f"{name}: ")

    def show(self, event: AgentEvent) -> None:
        if isinstance(event, TextChunk):
            self._write(event.text)
        elif isinstance(event, Citation):
            self._write(f"[{event.number}]")
            self._footnotes[event.number] = event.label
        elif isinstance(event, ConfirmationRequest):
            self._newline()
            self._write(f"\n? {event.summary}\n")
            for d in event.details:
                value = d.value.replace("\n", "\n      ")
                self._write(f"    {d.label}: {value}\n")
        elif isinstance(event, ActionOutcome):
            mark = "✓" if event.status is ActionStatus.COMPLETED else "✗"
            self._write(f"{mark} {event.message}\n")
        elif isinstance(event, TurnEnd):
            self._newline()
            if event.reason == "interrupted":
                self._write(f"⚠ {event.message}\n")
            for number, label in sorted(self._footnotes.items()):
                self._write(f"    [{number}] {label}\n")
            self._footnotes.clear()

    def _newline(self) -> None:
        if not self._at_line_start:
            self._write("\n")

    def _write(self, text: str) -> None:
        if text:
            self._out.write(text)
            self._out.flush()
            self._at_line_start = text.endswith("\n")


async def chat(
    agent: Agent,
    store: ConversationStore,
    conversation: Conversation,
    read_line: ReadLine,
    *,
    agent_name: str,
    out: TextIO = sys.stdout,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """The chat loop: read, run a turn, render it, save. Returns at /quit or end of input."""
    renderer = TerminalRenderer(out)
    while True:
        pending = conversation.pending
        line = await read_line("  [y]es / [n]o, or type something else > " if pending else "you > ")
        if line is None or line.strip() in QUIT:
            if line is None:
                out.write("\n")  # end of input: finish the prompt's line
            return
        line = line.strip()
        if not line:
            continue
        if pending is not None and line.lower() in ("y", "yes", "n", "no"):
            events = agent.answer(conversation, pending.id, accept=line.lower().startswith("y"))
        elif len(line) > MAX_MESSAGE_CHARS:
            out.write(f"✗ That's too long for one message (at most {MAX_MESSAGE_CHARS} characters).\n")
            continue
        else:
            events = agent.send(conversation, line)
        await _render(events, renderer, agent_name)
        try:
            conversation = await store.save(conversation, clock())
        except ConversationConflict:
            out.write("⚠ This conversation was changed somewhere else; loading the latest version.\n")
            conversation = await store.get(conversation.employee_id, conversation.id) or conversation


async def _render(events: AsyncIterator[AgentEvent], renderer: TerminalRenderer, agent_name: str) -> None:
    started = False
    async for event in events:
        if not started and isinstance(event, (TextChunk, Citation)):
            renderer.start(agent_name)
            started = True
        renderer.show(event)


def print_recent(conversation: Conversation, agent_name: str, out: TextIO = sys.stdout) -> None:
    lines = conversation.transcript()[-RESUME_LINES:]
    if lines:
        out.write("… earlier in this conversation:\n")
    for line in lines:
        who = "you" if line.role == "employee" else agent_name
        text = strip_markers(line.text) if line.role == "agent" else line.text
        out.write(f"{who}: {text}\n")
    if conversation.pending is not None:
        out.write(f"\n? {conversation.pending.proposal.summary}\n")


async def _read_line(prompt: str) -> str | None:
    try:
        return await asyncio.to_thread(input, prompt)
    except EOFError:
        return None


async def _run(args: argparse.Namespace) -> int:
    async with open_agent(args.config) as runtime:
        conversation = None if args.new else await runtime.conversations.latest(args.employee_id)
        now = datetime.now(UTC)
        conversation = conversation or Conversation(employee_id=args.employee_id, created_at=now, updated_at=now)
        name = runtime.agent.persona.name
        print(f"Chatting as {args.employee_id} with {name}. Type /quit to leave.\n")
        print_recent(conversation, name)
        await chat(runtime.agent, runtime.conversations, conversation, _read_line, agent_name=name)
    return 0


async def _set_password(args: argparse.Namespace) -> int:
    async with open_invites(args.config) as invites:
        account = await invites.accept(args.set_password, getpass("Choose a password: "))
        print(f"✓ password set for {account.email}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chat", description="Chat with an employee's onboarding agent.")
    parser.add_argument("employee_id", nargs="?", help="the employee to chat as, e.g. HR-EMP-00001")
    parser.add_argument("--new", action="store_true", help="start a new conversation")
    parser.add_argument("--set-password", metavar="CODE", help="choose a password with a code from HR, instead of chatting")
    parser.add_argument("--config", default="config", help="folder with company.yaml and blueprint.yaml")
    args = parser.parse_args(argv)
    if (args.employee_id is None) == (args.set_password is None):
        parser.error("give either an employee id to chat as, or --set-password CODE")
    logging.basicConfig(level=logging.WARNING, format="⚠ %(message)s")
    try:
        return asyncio.run(_run(args) if args.set_password is None else _set_password(args))
    except EXPECTED as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print()
        return 0


if __name__ == "__main__":
    sys.exit(main())
