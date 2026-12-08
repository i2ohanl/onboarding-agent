"""The agent core: one employee turn in, a stream of typed events out.

``send`` handles a new message from the employee; ``answer`` handles their reply
to a confirmation. Both run the same tool loop:

  call the model → stream its text (citation markers become ``Citation`` events)
  → run the tools it asked for → feed the results back → repeat,

until the model answers without tools, a change needs the employee's OK, or
something breaks. Every turn ends with exactly one ``TurnEnd``.

Both methods change the ``Conversation`` in place; the caller saves it after the
stream ends (conversation storage). The core never prints or sends anything, so
the CLI and the chat API are just different consumers of the events.

Failures, and what the employee gets:
* the model provider fails mid-answer → ``TurnEnd(interrupted)``, with
  ``retryable`` from the provider; the half-sent answer is left out of the
  history (it can't be unsent, but the model mustn't build on it);
* the answer hits the length limit → interrupted, also left out of the history;
* the model declines (refusal) → a short spoken apology, left out of the history;
* a tool fails → the model gets an error result and explains it; a bug inside a
  tool never ends the turn;
* more than ``max_rounds`` model calls → interrupted, so a confused model can't
  loop (and spend) forever.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.email import EmailProvider
from onboarding_agent.adapters.interfaces.hr import HRProvider
from onboarding_agent.adapters.interfaces.ticketing import TicketingProvider
from onboarding_agent.adapters.interfaces.llm import (
    LLMError,
    LLMProvider,
    TextDelta,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    TurnComplete,
)
from onboarding_agent.agent.stores.action_log import ActionLogStore
from onboarding_agent.agent.citation_filter import CitationFilter
from onboarding_agent.agent.prompt import system_prompt, turn_context
from onboarding_agent.agent.tools.base import ConfirmedTool, DirectTool, PolicySearch, Tool, ToolContext, ToolRefused
from onboarding_agent.models.agent.action_log import ActionDecision, ActionLogEntry
from onboarding_agent.models.agent.conversation import Conversation, PendingConfirmation, PendingProposal
from onboarding_agent.models.agent.events import (
    ActionOutcome,
    AgentEvent,
    ConfirmationDetail,
    ConfirmationRequest,
    TextChunk,
    TurnEnd,
)
from onboarding_agent.models.company.company import CompanyConfig
from onboarding_agent.models.persona.persona import resolve_persona
from onboarding_agent.onboarding.service import OnboardingService
from onboarding_agent.onboarding.store import PlanStoreError
from onboarding_agent.onboarding.view import PlanView

log = logging.getLogger(__name__)

MAX_ROUNDS = 8
MAX_MESSAGE_CHARS = 4000

# Speakable messages, in the agent's own voice.
CUT_OFF_RETRY = "Sorry, something went wrong on my side and my answer was cut off. Please try again in a moment."
CUT_OFF = "Sorry, something went wrong on my side and I couldn't finish that answer. The People Team can help if it keeps happening."
TOO_LONG = "Sorry, that answer got too long and was cut off. Could you ask about one part at a time?"
TOO_MANY_STEPS = "Sorry, that took more steps than I'm allowed, so I stopped. Could you ask about one thing at a time?"
REFUSED = "Sorry, I can't help with that one. If it's an HR question, the People Team can."
HR_DOWN = "I couldn't load your details from the HR system just now, so I can't answer safely. Please try again shortly."
NOT_IN_HR = "I can't find your record in the HR system, so I can't help yet. The People Team can sort that out."
NOTHING_PENDING = "There's nothing waiting for your answer, so I've left everything as it is."
TOOL_BUG = "Something went wrong on my side with that, so I couldn't finish it."
ONE_AT_A_TIME = "I can only ask the employee to confirm one change at a time. Ask about this one after they've answered."
DECLINED = "The employee declined, so nothing was done."
SUPERSEDED = "The employee sent a new message instead of answering, so nothing was done."


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _Unavailable(Exception):
    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class Agent:
    def __init__(
        self,
        *,
        llm: LLMProvider,
        tools: dict[str, Tool],
        company: CompanyConfig,
        hr: HRProvider,
        onboarding: OnboardingService,
        email: EmailProvider,
        ticketing: TicketingProvider,
        search: PolicySearch,
        action_log: ActionLogStore,
        clock: Callable[[], datetime] = _utc_now,
        max_rounds: int = MAX_ROUNDS,
    ) -> None:
        self._llm = llm
        self._tools = tools
        self._company = company
        self._hr = hr
        self._onboarding = onboarding
        self._email = email
        self._ticketing = ticketing
        self._search = search
        self._action_log = action_log
        self._clock = clock
        self._max_rounds = max_rounds
        self._specs = [t.spec() for t in tools.values()]
        # Baseline persona for now; per-employee overrides arrive with persona + user memory (component 10).
        self.persona = resolve_persona(company.persona, company.persona_limits, company.avatars, None)
        self._system = system_prompt(company, self.persona)

    # ---- entry points ---------------------------------------------------------------------

    async def send(self, conversation: Conversation, text: str) -> AsyncIterator[AgentEvent]:
        """The employee sent a message. Raises ValueError for an empty or over-long one (the
        client should have stopped it)."""
        text = text.strip()
        if not text or len(text) > MAX_MESSAGE_CHARS:
            raise ValueError(f"a message must be 1 to {MAX_MESSAGE_CHARS} characters")
        try:
            ctx = await self._context(conversation)
        except _Unavailable as exc:
            yield TurnEnd(reason="interrupted", message=str(exc), retryable=exc.retryable)
            return
        if conversation.pending is not None:
            # A new message instead of an answer counts as "no" (decided planning the agent core).
            pending = conversation.pending
            await self._log(ctx, pending, ActionDecision.DECLINED, None)
            self._close_pending(conversation, ToolResultPart(tool_call_id=pending.call.id, content=SUPERSEDED))
        conversation.add_user_parts([TextPart(text=await self._turn_context(ctx)), TextPart(text=text)])
        async for event in self._loop(conversation, ctx):
            yield event

    async def answer(self, conversation: Conversation, confirmation_id: str, accept: bool) -> AsyncIterator[AgentEvent]:
        """The employee answered a confirmation. A stale or repeated answer changes nothing."""
        pending = conversation.pending
        if pending is None or pending.id != confirmation_id:
            yield TextChunk(text=NOTHING_PENDING)
            yield TurnEnd(reason="complete")
            return
        try:
            ctx = await self._context(conversation)
        except _Unavailable as exc:
            # The question stays pending: the employee can answer again once HR is back.
            yield TurnEnd(reason="interrupted", message=str(exc), retryable=exc.retryable)
            return
        if accept:
            result = await self._execute(pending, ctx)
            await self._log(ctx, pending, ActionDecision.CONFIRMED, result)
            yield ActionOutcome(confirmation_id=pending.id, status=result.status, message=result.message,
                                retryable=result.retryable)
            outcome = ToolResultPart(tool_call_id=pending.call.id, content=result.message, is_error=not result.ok)
        else:
            await self._log(ctx, pending, ActionDecision.DECLINED, None)
            outcome = ToolResultPart(tool_call_id=pending.call.id, content=DECLINED)
        self._close_pending(conversation, outcome)
        async for event in self._loop(conversation, ctx):
            yield event

    # ---- the tool loop ---------------------------------------------------------------------

    async def _loop(self, conversation: Conversation, ctx: ToolContext) -> AsyncIterator[AgentEvent]:
        numbers: dict[str, int] = {}  # footnote numbers, shared by the turn's model calls
        passages_before = len(conversation.citations.refs)
        spacer = _Spacer()
        for _ in range(self._max_rounds):
            citations = CitationFilter(conversation.citations, numbers)
            spacer.new_call()
            complete: TurnComplete | None = None
            try:
                async for event in self._llm.stream_turn(
                    system=self._system, messages=conversation.messages, tools=self._specs
                ):
                    if isinstance(event, TextDelta):
                        for out in spacer.apply(citations.feed(event.text)):
                            yield out
                    elif isinstance(event, TurnComplete):
                        complete = event
            except LLMError as exc:
                for out in spacer.apply(citations.flush()):
                    yield out
                log.warning("model call failed for %s (retryable=%s): %s", ctx.employee.id, exc.retryable, exc)
                yield TurnEnd(reason="interrupted", message=CUT_OFF_RETRY if exc.retryable else CUT_OFF,
                              retryable=exc.retryable)
                return
            for out in spacer.apply(citations.flush()):
                yield out
            if citations.unknown:
                log.warning("model cited unknown references %s for %s", citations.unknown, ctx.employee.id)

            if complete is None:  # the provider broke its contract: no TurnComplete and no error
                log.error("model stream ended without a TurnComplete for %s", ctx.employee.id)
                yield TurnEnd(reason="interrupted", message=CUT_OFF_RETRY, retryable=True)
                return
            log.debug("model usage for %s: %s", ctx.employee.id, complete.usage)
            if complete.stop_reason == "max_tokens":
                yield TurnEnd(reason="interrupted", message=TOO_LONG)
                return
            if complete.stop_reason == "refusal":
                for out in spacer.apply([TextChunk(text=REFUSED)]):
                    yield out
                yield TurnEnd(reason="complete")
                return

            conversation.messages.append(complete.message)
            calls = complete.message.tool_calls
            if not calls:
                if len(conversation.citations.refs) > passages_before and not numbers:
                    # Policy search found passages this turn, yet the answer cites none: either it
                    # rightly found them irrelevant, or it answered without saying where from.
                    # Logged for now; the evaluation set (component 14) checks it properly.
                    log.info("answer for %s cites none of the passages found this turn", ctx.employee.id)
                yield TurnEnd(reason="complete")
                return
            results, pending = await self._run_calls(calls, ctx)
            if pending is not None:
                conversation.pending = pending
                yield ConfirmationRequest(
                    id=pending.id, action=pending.call.name, summary=pending.proposal.summary,
                    details=tuple(ConfirmationDetail(label=k, value=v) for k, v in pending.proposal.details),
                )
                yield TurnEnd(reason="awaiting_confirmation")
                return
            conversation.add_user_parts(results)
        log.warning("turn for %s stopped after %d model calls", ctx.employee.id, self._max_rounds)
        yield TurnEnd(reason="interrupted", message=TOO_MANY_STEPS)

    async def _run_calls(
        self, calls: list[ToolCallPart], ctx: ToolContext
    ) -> tuple[list[ToolResultPart], PendingConfirmation | None]:
        results: list[ToolResultPart] = []
        pending: PendingConfirmation | None = None
        for call in calls:
            tool = self._tools.get(call.name)
            if tool is None:
                results.append(_error(call, f"There's no tool called '{call.name}'."))
                continue
            try:
                args = tool.parse(call.input)
                if isinstance(tool, DirectTool):
                    results.append(ToolResultPart(tool_call_id=call.id, content=await tool.run(args, ctx)))
                elif pending is not None:
                    results.append(_error(call, ONE_AT_A_TIME))
                else:
                    assert isinstance(tool, ConfirmedTool)
                    proposal = await tool.propose(args, ctx)
                    pending = PendingConfirmation(
                        call=call,
                        proposal=PendingProposal(
                            summary=proposal.summary,
                            details=[(d.label, d.value) for d in proposal.details],
                            task_id=proposal.task_id,
                            fields=list(proposal.fields),
                            recipient=proposal.recipient,
                        ),
                        asked_at=self._clock(),
                    )
            except ToolRefused as exc:
                results.append(_error(call, str(exc)))
            except Exception:  # a bug in a tool must not end the turn
                log.exception("tool %s failed for %s", call.name, ctx.employee.id)
                results.append(_error(call, TOOL_BUG))
        if pending is not None:
            pending.held_results = results
        return results, pending

    async def _execute(self, pending: PendingConfirmation, ctx: ToolContext) -> ActionResult:
        tool = self._tools.get(pending.call.name)
        if not isinstance(tool, ConfirmedTool):  # the tool was switched off since the question was asked
            return ActionResult.failed("I can't do that any more, so nothing was changed.")
        try:
            return await tool.execute(tool.parse(pending.call.input), ctx)
        except ToolRefused as exc:  # e.g. config changed since the question was asked
            return ActionResult.failed(f"Nothing was changed: {exc}")
        except Exception:
            log.exception("executing %s failed for %s", pending.call.name, ctx.employee.id)
            return ActionResult.failed(
                "Something went wrong on my side while doing that. Please check with the People Team before trying again."
            )

    # ---- helpers ------------------------------------------------------------------------------

    async def _context(self, conversation: Conversation) -> ToolContext:
        """Load the signed-in employee. Without their HR record there's no safe answer: policy
        search filters by it, and the plan and tools act on it."""
        try:
            employee = await self._hr.get_employee(conversation.employee_id)
        except AdapterError as exc:  # includes NotConnectedError
            log.warning("couldn't load %s from HR: %s", conversation.employee_id, exc)
            raise _Unavailable(HR_DOWN, retryable=True) from None
        if employee is None:
            raise _Unavailable(NOT_IN_HR, retryable=False)
        return ToolContext(
            employee=employee, company=self._company, onboarding=self._onboarding, hr=self._hr,
            email=self._email, ticketing=self._ticketing, search=self._search, citations=conversation.citations, clock=self._clock,
        )

    async def _turn_context(self, ctx: ToolContext) -> str:
        plan: PlanView | None = None
        try:
            plan = await self._onboarding.get_plan(ctx.employee.id)
        except PlanStoreError as exc:
            log.warning("couldn't load the plan for %s: %s", ctx.employee.id, exc)
            return turn_context(ctx.employee, None, ctx.today, plan_unavailable=True)
        return turn_context(ctx.employee, plan, ctx.today)

    def _close_pending(self, conversation: Conversation, outcome: ToolResultPart) -> None:
        pending = conversation.pending
        assert pending is not None
        conversation.pending = None
        conversation.add_user_parts([*pending.held_results, outcome])

    async def _log(self, ctx: ToolContext, pending: PendingConfirmation, decision: ActionDecision,
                   result: ActionResult | None) -> None:
        entry = ActionLogEntry(
            employee_id=ctx.employee.id, action=pending.call.name, task_id=pending.proposal.task_id,
            fields=tuple(pending.proposal.fields), recipient=pending.proposal.recipient,
            decision=decision, status=result.status if result else None, at=self._clock(),
        )
        try:
            await self._action_log.record(entry)
        except Exception:  # the action already happened (or was declined); don't fail the employee's turn
            log.exception("couldn't write the action log entry for %s", ctx.employee.id)


class _Spacer:
    """Separates text from different model calls in one turn: "Let me check." then, after a
    tool call, "You get 25 days." must not run together as "check.You get"."""

    def __init__(self) -> None:
        self._said_something = False
        self._break_due = False

    def new_call(self) -> None:
        self._break_due = self._said_something

    def apply(self, events: list[Any]) -> list[Any]:
        out = []
        for event in events:
            if isinstance(event, TextChunk):
                if self._break_due:
                    event = TextChunk(text="\n\n" + event.text.lstrip())
                    self._break_due = False
                self._said_something = True
            out.append(event)
        return out


def _error(call: ToolCallPart, message: str) -> ToolResultPart:
    return ToolResultPart(tool_call_id=call.id, content=message, is_error=True)

