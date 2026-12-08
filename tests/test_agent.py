"""The agent core with a scripted model: the tool loop, its failure paths, and confirmations."""

from types import SimpleNamespace

import pytest
from agent_helpers import (
    HR_USER,
    NOW,
    FakeSearch,
    InMemoryPlanStore,
    MemoryActionLog,
    ScriptedLLM,
    WritableHR,
    blueprint,
    company,
    reply,
    service_desk,
)
from onboarding_helpers import FakeTicketing

from onboarding_agent.adapters.base import ActionStatus, AdapterError
from onboarding_agent.adapters.interfaces.llm import LLMError, TextPart, ToolResultPart
from onboarding_agent.adapters.not_connected import NotConnectedEmail
from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.agent import agent as agent_module
from onboarding_agent.agent.agent import Agent
from onboarding_agent.agent.platform_rules import PLATFORM_RULES
from onboarding_agent.agent.tools.base import ToolSetup
from onboarding_agent.agent.tools.catalog import build_tools
from onboarding_agent.models import TaskStatus
from onboarding_agent.models.agent.action_log import ActionDecision
from onboarding_agent.models.agent.conversation import CONTEXT_HEADER, Conversation
from onboarding_agent.models.agent.events import (
    ActionOutcome,
    Citation,
    ConfirmationRequest,
    TextChunk,
    TurnEnd,
)
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.onboarding.service import OnboardingService
from onboarding_agent.onboarding.store import PlanStoreError

LEAVE = PolicyHit(policy_id="annual-leave-uk", title="UK Annual Leave Policy", section=["Entitlement"],
                  text="Full-time employees get 25 days of annual leave a year.", score=0.74)
BOTH_FIELDS = {"values": {"tshirt_size": "M", "dietary_requirements": "vegetarian"}, "task_id": "personal-details"}


def setup(employee, *turns, hr=None, search=None, store=None, action_log=None, email=None, max_rounds=8,
          desk=None):
    config = company()
    raw_hr = hr or WritableHR(employee)
    wrapped = CoercingHRProvider(raw_hr, config.custom_fields)
    onboarding = OnboardingService(blueprint=blueprint(), hr=raw_hr, ticketing=FakeTicketing(),
                                   store=store or InMemoryPlanStore(), timezone=config.timezone, clock=lambda: NOW)
    llm = ScriptedLLM(*turns)
    log = action_log or MemoryActionLog()
    ticketing = FakeTicketing()
    agent = Agent(llm=llm, tools=build_tools(ToolSetup(config, wrapped, desk)), company=config, hr=wrapped, onboarding=onboarding,
                  email=email or NotConnectedEmail(), ticketing=ticketing, search=search or FakeSearch([LEAVE]), action_log=log,
                  clock=lambda: NOW, max_rounds=max_rounds)
    conversation = Conversation(employee_id=employee.id, created_at=NOW, updated_at=NOW)
    return SimpleNamespace(agent=agent, llm=llm, hr=raw_hr, onboarding=onboarding, log=log, conversation=conversation,
                           ticketing=ticketing)


async def send(s, text):
    return [e async for e in s.agent.send(s.conversation, text)]


async def answer(s, confirmation_id, accept):
    return [e async for e in s.agent.answer(s.conversation, confirmation_id, accept)]


def text_of(events):
    return "".join(e.text for e in events if isinstance(e, TextChunk))


def roles(messages):
    return [m.role for m in messages]


def last_results(s):
    return [p for p in s.conversation.messages[-1].parts if isinstance(p, ToolResultPart)]


# ---- plain answers and the prompt --------------------------------------------------------------

async def test_a_plain_answer(london_employee):
    s = setup(london_employee, reply("Hello ", "Priya!"))
    events = await send(s, "  hi  ")
    assert text_of(events) == "Hello Priya!" and events[-1] == TurnEnd(reason="complete")
    assert roles(s.conversation.messages) == ["user", "assistant"]
    context, said = s.conversation.messages[0].parts
    assert context.text.startswith(CONTEXT_HEADER) and "Today is Wednesday 2 December 2026." in context.text
    assert said.text == "hi"
    assert [(t.role, t.text) for t in s.conversation.transcript()] == [("employee", "hi"), ("agent", "Hello Priya!")]


async def test_the_model_gets_the_layered_system_prompt_and_every_tool(london_employee):
    s = setup(london_employee, reply("Hi."))
    await send(s, "hi")
    assert s.llm.system[0].text == PLATFORM_RULES
    assert {t.name for t in s.llm.tools} == {"search_policies", "get_my_plan", "complete_task",
                                             "get_leave_balance", "escalate", "update_my_details",
                                             "get_my_requests"}


@pytest.mark.parametrize("text", ["", "   ", "x" * 4001])
async def test_empty_or_huge_messages_are_a_caller_error(london_employee, text):
    s = setup(london_employee)
    with pytest.raises(ValueError):
        await send(s, text)


async def test_context_says_when_the_plan_cannot_be_loaded(london_employee):
    class Down(InMemoryPlanStore):
        async def get_plan(self, employee_id):
            raise PlanStoreError("mongo down")

    s = setup(london_employee, reply("Hi."), store=Down())
    await send(s, "hi")
    assert "couldn't be loaded just now" in s.conversation.messages[0].parts[0].text


# ---- tools and citations -------------------------------------------------------------------------

async def test_policy_answer_with_citation(london_employee):
    s = setup(london_employee,
              reply("Let me check.", calls=[("search_policies", {"query": "holiday"})]),
              reply("You get 25 days a year [P", "1]."))
    events = await send(s, "How much holiday do I get?")
    assert text_of(events) == "Let me check.\n\nYou get 25 days a year."
    [citation] = [e for e in events if isinstance(e, Citation)]
    assert (citation.number, citation.label) == (1, "UK Annual Leave Policy, Entitlement")
    # The search result went back to the model with its reference.
    assert last_results(s) == [] and "[P1] UK Annual Leave Policy" in s.llm.requests[1][-1].parts[0].content
    assert roles(s.conversation.messages) == ["user", "assistant", "user", "assistant"]
    # The stored answer keeps its marker, so the model sees its own earlier citations consistently.
    assert s.conversation.messages[-1].text == "You get 25 days a year [P1]."


async def test_an_answer_that_cites_none_of_the_found_passages_is_logged(london_employee, caplog):
    caplog.set_level("INFO")
    s = setup(london_employee, reply(calls=[("search_policies", {"query": "holiday"})]), reply("You get 25 days."))
    await send(s, "holiday?")
    assert "cites none of the passages" in caplog.text


async def test_tool_problems_go_back_to_the_model_as_errors(london_employee, monkeypatch):
    async def broken(self, args, ctx):
        raise RuntimeError("bug")

    monkeypatch.setattr("onboarding_agent.agent.tools.hr.GetLeaveBalance.run", broken)
    s = setup(london_employee,
              reply(calls=[("no_such_tool", {}), ("search_policies", {"query": ""}), ("get_leave_balance", {})]),
              reply("Sorry, I couldn't check that."))
    events = await send(s, "leave?")
    results = s.llm.requests[1][-1].parts
    assert [r.is_error for r in results] == [True, True, True]
    assert "no tool called 'no_such_tool'" in results[0].content
    assert "That input isn't valid" in results[1].content
    assert results[2].content == agent_module.TOOL_BUG
    assert events[-1] == TurnEnd(reason="complete")


async def test_too_many_rounds_stops_the_turn(london_employee):
    loop = [reply(calls=[("get_my_plan", {})]) for _ in range(3)]
    s = setup(london_employee, *loop, max_rounds=3)
    events = await send(s, "plan?")
    assert events[-1] == TurnEnd(reason="interrupted", message=agent_module.TOO_MANY_STEPS)
    assert s.conversation.messages[-1].role == "user"  # the last tool results, ready for the next turn


# ---- model failures ---------------------------------------------------------------------------------

@pytest.mark.parametrize(("retryable", "message"), [(True, agent_module.CUT_OFF_RETRY), (False, agent_module.CUT_OFF)])
async def test_answer_breaking_off_midway(london_employee, retryable, message):
    s = setup(london_employee, reply("You get 25", error=LLMError("connection reset", retryable=retryable)))
    events = await send(s, "holiday?")
    assert text_of(events) == "You get 25"
    assert events[-1] == TurnEnd(reason="interrupted", message=message, retryable=retryable)
    assert roles(s.conversation.messages) == ["user"]  # the half answer isn't kept


async def test_after_a_failure_the_next_message_joins_the_unanswered_one(london_employee):
    s = setup(london_employee, reply(error=LLMError("down", retryable=True)), reply("Hi!"))
    await send(s, "first")
    await send(s, "second")
    assert roles(s.llm.requests[1]) == ["user"]  # user and assistant turns still alternate
    texts = [p.text for p in s.llm.requests[1][0].parts if isinstance(p, TextPart)]
    assert texts[1] == "first" and texts[3] == "second"


async def test_length_limit(london_employee):
    s = setup(london_employee, reply("A very long", stop="max_tokens"))
    events = await send(s, "explain everything")
    assert events[-1] == TurnEnd(reason="interrupted", message=agent_module.TOO_LONG)
    assert roles(s.conversation.messages) == ["user"]


async def test_refusal(london_employee):
    s = setup(london_employee, reply(stop="refusal"))
    events = await send(s, "something odd")
    assert text_of(events) == agent_module.REFUSED and events[-1] == TurnEnd(reason="complete")
    assert roles(s.conversation.messages) == ["user"]


@pytest.mark.parametrize(("hr_state", "message", "retryable"), [
    ("down", agent_module.HR_DOWN, True), ("missing", agent_module.NOT_IN_HR, False),
])
async def test_no_answer_without_the_hr_record(london_employee, hr_state, message, retryable):
    hr = WritableHR(london_employee)
    if hr_state == "down":
        hr.down = True
    else:
        hr.employees.clear()
    s = setup(london_employee, hr=hr)
    events = await send(s, "hi")
    assert events == [TurnEnd(reason="interrupted", message=message, retryable=retryable)]
    assert s.llm.requests == []


# ---- confirmations ---------------------------------------------------------------------------------

async def ready_for_details(s):
    """Plan created and the welcome chat done, so personal-details can be finished."""
    await s.onboarding.create_plan(s.conversation.employee_id, HR_USER)
    await s.onboarding.complete_task(s.conversation.employee_id, "welcome-chat", HR_USER)


async def test_a_change_waits_for_the_employee(london_employee):
    s = setup(london_employee, reply("Got it.", calls=[("update_my_details", BOTH_FIELDS)]))
    await ready_for_details(s)
    events = await send(s, "I'm a medium and vegetarian")
    request = events[-2]
    assert isinstance(request, ConfirmationRequest) and request.action == "update_my_details"
    assert request.summary.startswith("I'll update your tshirt size to M and dietary requirements to vegetarian")
    assert events[-1] == TurnEnd(reason="awaiting_confirmation")
    assert s.hr.writes == [] and s.conversation.pending.id == request.id
    assert roles(s.conversation.messages) == ["user", "assistant"]  # the result waits for the answer


async def test_accepting_runs_it_logs_it_and_lets_the_model_reply(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("All done!"))
    await ready_for_details(s)
    request = (await send(s, "M, vegetarian"))[-2]

    events = await answer(s, request.id, accept=True)
    outcome = events[0]
    assert isinstance(outcome, ActionOutcome) and outcome.status is ActionStatus.COMPLETED
    assert "ticked off 'Confirm your personal details'" in outcome.message
    assert text_of(events) == "All done!" and events[-1] == TurnEnd(reason="complete")
    assert s.hr.writes == [("HR-EMP-00001", {"tshirt_size": "M", "dietary_requirements": "vegetarian"})]
    plan = await s.onboarding.get_plan("HR-EMP-00001")
    assert plan.task("personal-details").task.status is TaskStatus.DONE

    [entry] = s.log.entries
    assert (entry.action, entry.task_id, entry.fields, entry.decision, entry.status) == (
        "update_my_details", "personal-details", ("tshirt_size", "dietary_requirements"),
        ActionDecision.CONFIRMED, ActionStatus.COMPLETED,
    )
    assert s.conversation.pending is None
    [result] = s.llm.requests[1][-1].parts
    assert result.content == outcome.message and not result.is_error


async def test_declining_changes_nothing(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("No problem."))
    await ready_for_details(s)
    request = (await send(s, "M, vegetarian"))[-2]
    events = await answer(s, request.id, accept=False)
    assert not any(isinstance(e, ActionOutcome) for e in events)
    assert s.hr.writes == []
    assert s.log.entries[0].decision is ActionDecision.DECLINED and s.log.entries[0].status is None
    assert s.llm.requests[1][-1].parts[0].content == agent_module.DECLINED


async def test_a_stale_or_repeated_answer_does_nothing(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("Done."))
    await ready_for_details(s)
    request = (await send(s, "M, vegetarian"))[-2]
    await answer(s, request.id, accept=True)
    events = await answer(s, request.id, accept=True)  # double click
    assert text_of(events) == agent_module.NOTHING_PENDING
    assert len(s.hr.writes) == 1 and len(s.llm.requests) == 2


async def test_a_new_message_instead_of_an_answer_counts_as_no(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("Sure, what else?"))
    await ready_for_details(s)
    await send(s, "M, vegetarian")
    await send(s, "actually, something else")
    assert s.hr.writes == [] and s.conversation.pending is None
    assert s.log.entries[0].decision is ActionDecision.DECLINED
    result, context, said = s.llm.requests[1][-1].parts
    assert result.content == agent_module.SUPERSEDED
    assert context.text.startswith(CONTEXT_HEADER) and said.text == "actually, something else"


async def test_only_one_confirmation_per_turn_and_all_results_return_together(london_employee):
    s = setup(london_employee,
              reply(calls=[("get_my_plan", {}), ("update_my_details", BOTH_FIELDS),
                           ("escalate", {"subject": "Gym", "summary": "Gym question"})]),
              reply("Done."))
    await ready_for_details(s)
    request = (await send(s, "do it all"))[-2]
    assert request.action == "update_my_details"
    await answer(s, request.id, accept=True)
    results = s.llm.requests[1][-1].parts
    assert [r.tool_call_id for r in results] == ["call-1", "call-3", "call-2"]
    assert results[1].content == agent_module.ONE_AT_A_TIME and results[1].is_error
    assert not results[2].is_error


async def test_escalation_while_email_is_off_gives_the_manual_contact(london_employee):
    s = setup(london_employee,
              reply(calls=[("escalate", {"subject": "Gym", "summary": "Is gym membership covered?"})]),
              reply("I couldn't send it, but here's how to reach them."))
    request = (await send(s, "is my gym covered?"))[-2]
    assert request.summary == 'I\'ll email the People Team about "Gym". OK?'
    outcome = (await answer(s, request.id, accept=True))[0]
    assert outcome.status is ActionStatus.NOT_CONNECTED and "2nd floor" in outcome.message
    entry = s.log.entries[0]
    assert (entry.action, entry.recipient, entry.fields) == ("escalate", "People Team", ())


async def test_a_refused_proposal_is_not_a_confirmation(london_employee):
    """The welcome chat isn't done, so personal-details is blocked: the model hears why, nobody is asked."""
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("Let's meet first."))
    await s.onboarding.create_plan("HR-EMP-00001", HR_USER)
    events = await send(s, "M, vegetarian")
    assert not any(isinstance(e, ConfirmationRequest) for e in events)
    assert "waiting on" in s.llm.requests[1][-1].parts[0].content


async def test_action_log_failure_does_not_fail_the_turn(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]), reply("Done."),
              action_log=MemoryActionLog(fail=True))
    await ready_for_details(s)
    request = (await send(s, "M, vegetarian"))[-2]
    events = await answer(s, request.id, accept=True)
    assert events[0].status is ActionStatus.COMPLETED and events[-1] == TurnEnd(reason="complete")


async def test_answer_while_hr_is_down_keeps_the_question(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", BOTH_FIELDS)]))
    await ready_for_details(s)
    request = (await send(s, "M, vegetarian"))[-2]
    s.hr.down = True
    events = await answer(s, request.id, accept=True)
    assert events == [TurnEnd(reason="interrupted", message=agent_module.HR_DOWN, retryable=True)]
    assert s.conversation.pending is not None and s.hr.writes == []


async def test_a_failing_action_is_reported_not_raised(london_employee):
    s = setup(london_employee, reply(calls=[("update_my_details", {"values": {"tshirt_size": "M"}})]), reply("Hmm."))
    request = (await send(s, "M please"))[-2]
    s.hr.update_raises = AdapterError("HR down")
    outcome = (await answer(s, request.id, accept=True))[0]
    assert outcome.status is ActionStatus.FAILED and outcome.retryable
    assert s.llm.requests[1][-1].parts[0].is_error


async def test_a_service_request_is_raised_only_after_the_employee_accepts(london_employee):
    salesforce = {"request_type": "application-access", "item": "Salesforce", "details": "To see client accounts"}
    s = setup(london_employee, reply(calls=[("raise_service_request", salesforce)]), reply("Done, it's DESK-1."),
              desk=service_desk())
    request = (await send(s, "can I get Salesforce?"))[-2]
    assert isinstance(request, ConfirmationRequest)
    assert request.summary == "I'll raise a ticket with the IT Service Desk for access to an application: Salesforce. OK?"
    assert s.ticketing.requests == []  # nothing raised while the employee is deciding

    outcome = (await answer(s, request.id, accept=True))[0]
    assert outcome.status is ActionStatus.COMPLETED
    assert [r.summary for r in s.ticketing.requests] == ["Access to an application: Salesforce for Priya Shah"]
    entry = s.log.entries[0]
    assert (entry.action, entry.recipient, entry.decision) == ("raise_service_request", "IT Service Desk",
                                                              ActionDecision.CONFIRMED)
    assert (await s.onboarding.get_plan(london_employee.id)) is None  # not an onboarding task
