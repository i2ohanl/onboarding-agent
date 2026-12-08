"""The agent's tools, run directly (no LLM): inputs, results, refusals and failure paths."""

import pytest
from agent_helpers import HR_USER, FakeEmail, FakeSearch, InMemoryPlanStore, WritableHR, make_context, service_desk
from onboarding_helpers import FakeHR

from onboarding_agent.adapters.base import ActionResult, ActionStatus, AdapterError, NotConnectedError
from onboarding_agent.adapters.interfaces.hr import LeaveBalance
from onboarding_agent.models.agent.citations import MARKER_PATTERN, CitationRegistry
from onboarding_agent.agent.tools import catalog
from onboarding_agent.agent.tools.base import ConfirmedTool, DirectTool, Tool, ToolRefused, ToolSetup, json_schema
from onboarding_agent.agent.tools.catalog import TOOLS, build_tools
from onboarding_agent.agent.tools.escalate import Escalate
from onboarding_agent.agent.tools.hr import GetLeaveBalance, UpdateMyDetails
from onboarding_agent.agent.tools.plan import NO_PLAN, STORE_DOWN, CompleteTask, GetMyPlan
from onboarding_agent.agent.tools.policies import SearchPolicies
from onboarding_agent.models import ActorKind, TaskStatus
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.onboarding.store import PlanStoreError
from onboarding_agent.policies.store import StoreError

LEAVE = PolicyHit(policy_id="annual-leave-uk", title="UK Annual Leave Policy", section=["Entitlement"],
                  text="Full-time employees get 25 days of annual leave a year.", score=0.74)
CARRY = PolicyHit(policy_id="annual-leave-uk", title="UK Annual Leave Policy", section=["Carrying over"],
                  text="You can carry over up to 5 days.", score=0.71)


async def run(tool, raw, ctx):
    return await tool.run(tool.parse(raw), ctx)


@pytest.fixture
def hr(london_employee):
    return WritableHR(london_employee)


@pytest.fixture
def ctx(london_employee, hr):
    return make_context(london_employee, hr=hr)


@pytest.fixture
async def with_plan(ctx, london_employee):
    await ctx.onboarding.create_plan(london_employee.id, HR_USER)
    return ctx


async def task_status(ctx, task_id):
    return (await ctx.onboarding.get_plan(ctx.employee.id)).task(task_id).task


# ---- catalog and schemas --------------------------------------------------------------

def test_catalog_offers_every_tool_with_a_valid_spec(ctx):
    tools = build_tools(ToolSetup(ctx.company, ctx.hr, service_desk()))
    assert set(tools) == {"search_policies", "get_my_plan", "complete_task", "get_leave_balance",
                          "escalate", "update_my_details", "get_my_requests", "raise_service_request"}
    for tool in tools.values():
        spec = tool.spec()
        assert spec.input_schema["type"] == "object"
        assert "$ref" not in str(spec.input_schema) and "$defs" not in spec.input_schema
    assert isinstance(tools["escalate"], ConfirmedTool) and isinstance(tools["update_my_details"], ConfirmedTool)
    assert isinstance(tools["complete_task"], DirectTool)


def test_every_tool_class_is_listed_in_the_catalog():
    """A tool written but not added to TOOLS would silently never be offered."""
    def concrete(cls):
        for sub in cls.__subclasses__():
            yield from ([sub] if not getattr(sub, "__abstractmethods__", None) else []) + list(concrete(sub))
    ours = {c for c in concrete(Tool) if c.__module__.startswith("onboarding_agent.")}  # not tests' fakes
    assert ours - set(TOOLS) == set()


def test_a_tool_that_declines_is_left_out_and_names_must_be_unique(ctx, monkeypatch):
    class Twin(SearchPolicies):
        pass

    monkeypatch.setattr(catalog, "TOOLS", (SearchPolicies, Twin))
    with pytest.raises(ValueError, match="share a name"):
        build_tools(ToolSetup(ctx.company, ctx.hr))

    monkeypatch.setattr(Twin, "from_setup", classmethod(lambda cls, setup: None))
    assert list(build_tools(ToolSetup(ctx.company, ctx.hr))) == ["search_policies"]


def test_update_tool_is_left_out_when_nothing_is_writable(ctx, london_employee):
    assert "update_my_details" not in build_tools(ToolSetup(ctx.company, WritableHR(london_employee, writable=())))


def test_update_schema_offers_only_writable_fields_with_their_allowed_values(ctx, london_employee):
    tool = UpdateMyDetails(("tshirt_size",), ctx.company.custom_fields)
    values = tool.spec().input_schema["properties"]["values"]["properties"]
    assert list(values) == ["tshirt_size"]
    assert values["tshirt_size"]["anyOf"][0]["enum"] == ["XS", "S", "M", "L", "XL", "XXL"]


@pytest.mark.parametrize("raw", [
    {"query": "leave", "employee_id": "HR-EMP-00002"},  # the session decides who, never the model
    {"query": ""},
    {},
])
def test_bad_input_is_refused_with_a_message_the_model_can_act_on(raw):
    with pytest.raises(ToolRefused, match="That input isn't valid"):
        SearchPolicies().parse(raw)


def test_json_schema_writes_nested_models_in_place(ctx):
    schema = json_schema(UpdateMyDetails(("tshirt_size",), ctx.company.custom_fields).input_model)
    assert schema["properties"]["values"]["type"] == "object"


# ---- citations --------------------------------------------------------------------------

def test_references_are_numbered_and_reused_for_the_same_passage():
    reg = CitationRegistry()
    assert (reg.add(LEAVE), reg.add(CARRY), reg.add(LEAVE.model_copy(update={"score": 0.9}))) == ("P1", "P2", "P1")
    assert reg.get("P2") == CARRY and reg.get("P9") is None
    assert [m.group() for m in MARKER_PATTERN.finditer("25 days [P1], carry [P2, P3]. [p3] [P]")] == ["[P1]", "[P2, P3]"]


# ---- search_policies -------------------------------------------------------------------

async def test_search_returns_passages_with_references_and_no_scores(london_employee):
    search = FakeSearch([LEAVE, CARRY])
    ctx = make_context(london_employee, search=search)
    text = await run(SearchPolicies(), {"query": "  holiday  "}, ctx)
    assert text == (
        "[P1] UK Annual Leave Policy, Entitlement\nFull-time employees get 25 days of annual leave a year.\n\n"
        "[P2] UK Annual Leave Policy, Carrying over\nYou can carry over up to 5 days."
    )
    assert "0.7" not in text
    assert search.questions == ["holiday"]
    assert ctx.citations.get("P1") == LEAVE


async def test_search_with_no_results_says_so(ctx):
    assert (await run(SearchPolicies(), {"query": "pets"}, ctx)).startswith("No policy passages matched.")


@pytest.mark.parametrize("error", [AdapterError("ollama down"), StoreError("mongo down")])
async def test_search_outage_is_an_error_not_no_results(london_employee, error):
    ctx = make_context(london_employee, search=FakeSearch(error=error))
    with pytest.raises(ToolRefused, match="couldn't search the policies"):
        await run(SearchPolicies(), {"query": "holiday"}, ctx)


# ---- get_my_plan ------------------------------------------------------------------------------

async def test_plan_lists_tasks_with_ids_who_does_them_and_blockers(with_plan):
    text = await run(GetMyPlan(), {}, with_plan)
    assert text.startswith("0 of 9 tasks finished. Today is Wednesday 2 December 2026.")
    assert ('- personal-details: "Confirm your personal details": to do, due Wednesday 2 December 2026 (due today).'
            in text)
    assert "ask the employee for their tshirt size and dietary requirements, then call update_my_details" in text
    assert "Waiting on: Meet your onboarding agent." in text
    assert "The employee does this; guide them" in text
    assert "IT Service Desk handles this." in text
    assert "Problem: I wanted to raise a ticket" not in text  # FakeTicketing works: no problem recorded
    assert "Ticket IT-1 is open." in text


async def test_plan_shows_finished_tasks_briefly(with_plan):
    await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)
    text = await run(GetMyPlan(), {}, with_plan)
    assert '- welcome-chat: "Meet your onboarding agent": done.' in text


async def test_no_plan_yet(ctx):
    with pytest.raises(ToolRefused, match="don't have an onboarding plan yet"):
        await run(GetMyPlan(), {}, ctx)


class BrokenStore(InMemoryPlanStore):
    async def get_plan(self, employee_id):
        raise PlanStoreError("mongo down")


async def test_plan_store_outage(london_employee):
    ctx = make_context(london_employee, store=BrokenStore())
    with pytest.raises(ToolRefused, match=STORE_DOWN):
        await run(GetMyPlan(), {}, ctx)


# ---- complete_task -----------------------------------------------------------------------------

async def test_completing_a_guided_task_records_the_employee(with_plan):
    assert await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan) == "Marked 'Meet your onboarding agent' as done."
    task = await task_status(with_plan, "welcome-chat")
    assert task.status is TaskStatus.DONE
    assert (task.status_changed_by.kind, task.status_changed_by.id) == (ActorKind.EMPLOYEE, "HR-EMP-00001")


async def test_completing_twice_is_not_an_error(with_plan):
    await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)
    assert "already done" in await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)


@pytest.mark.parametrize(("task_id", "message"), [
    ("personal-details", "I complete 'Confirm your personal details' myself"),
    ("read-handbook", "waiting on 'Meet your onboarding agent'"),
    ("no-such-task", "can't find a task called 'no-such-task'"),
])
async def test_tasks_the_employee_cannot_tick_off_are_refused(with_plan, task_id, message):
    with pytest.raises(ToolRefused, match=message):
        await run(CompleteTask(), {"task_id": task_id}, with_plan)


async def test_completing_without_a_plan(ctx):
    with pytest.raises(ToolRefused, match=NO_PLAN[:30]):
        await run(CompleteTask(), {"task_id": "welcome-chat"}, ctx)


# ---- get_leave_balance ---------------------------------------------------------------------------

async def test_leave_balance_in_days(ctx, hr):
    hr.balances = [LeaveBalance(leave_type="Annual Leave", allocated=25, taken=3, pending_approval=1, remaining=21.5)]
    assert await run(GetLeaveBalance(), {}, ctx) == (
        "- Annual Leave: 21.5 days remaining (25 days allocated, 3 days taken, 1 day waiting for approval)."
    )


async def test_no_leave_balances(ctx):
    assert "no leave balances" in await run(GetLeaveBalance(), {}, ctx)


async def test_leave_when_hr_is_down(ctx, hr):
    hr.down = True
    with pytest.raises(ToolRefused, match="couldn't reach the HR system"):
        await run(GetLeaveBalance(), {}, ctx)


async def test_leave_when_hr_is_not_connected(london_employee):
    class Off(WritableHR):
        async def get_leave_balances(self, employee_id, as_of):
            raise NotConnectedError("I wanted to check your leave balance, but I don't have access to the HR system yet.")

    ctx = make_context(london_employee, hr=Off(london_employee))
    with pytest.raises(ToolRefused, match="don't have access to the HR system yet"):
        await run(GetLeaveBalance(), {}, ctx)


# ---- update_my_details -------------------------------------------------------------------------------

def update_tool(ctx):
    return build_tools(ToolSetup(ctx.company, ctx.hr))["update_my_details"]


async def test_proposing_changes_nothing_and_describes_the_change(ctx, hr):
    tool = update_tool(ctx)
    proposal = await tool.propose(tool.parse({"values": {"tshirt_size": "M"}}), ctx)
    assert proposal.summary == "I'll update your tshirt size to M in the HR system. OK?"
    assert [(d.label, d.value) for d in proposal.details] == [("tshirt size", "M")]
    assert (proposal.fields, proposal.task_id) == (("tshirt_size",), None)
    assert hr.writes == []


async def test_executing_writes_to_hr(ctx, hr):
    tool = update_tool(ctx)
    result = await tool.execute(tool.parse({"values": {"tshirt_size": "M"}}), ctx)
    assert result.ok and hr.writes == [("HR-EMP-00001", {"tshirt_size": "M"})]


@pytest.mark.parametrize("raw", [
    {"values": {"tshirt_size": "Medium"}},  # not an allowed value
    {"values": {"salary": 1_000_000}},  # not writable
    {"values": {"dietary_requirements": ""}},
    {"values": {"tshirt_size": "M"}, "task_id": "Not An Id"},
])
def test_invalid_changes_are_refused_before_anything_is_proposed(ctx, raw):
    with pytest.raises(ToolRefused):
        update_tool(ctx).parse(raw)


async def test_an_empty_change_is_refused(ctx):
    tool = update_tool(ctx)
    with pytest.raises(ToolRefused, match="nothing to update"):
        await tool.propose(tool.parse({"values": {}}), ctx)


async def test_finishing_a_task_needs_every_field_it_asks_for(with_plan):
    await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)
    tool = update_tool(with_plan)
    with pytest.raises(ToolRefused, match="I also need your dietary requirements"):
        await tool.propose(tool.parse({"values": {"tshirt_size": "M"}, "task_id": "personal-details"}), with_plan)


async def test_a_blocked_task_is_refused(with_plan):
    tool = update_tool(with_plan)
    args = tool.parse({"values": {"tshirt_size": "M", "dietary_requirements": "none"}, "task_id": "personal-details"})
    with pytest.raises(ToolRefused, match="waiting on Meet your onboarding agent"):
        await tool.propose(args, with_plan)


@pytest.mark.parametrize(("task_id", "message"), [("read-handbook", "isn't done by updating"), ("nope", "can't find")])
async def test_the_wrong_task_is_refused(with_plan, task_id, message):
    tool = update_tool(with_plan)
    with pytest.raises(ToolRefused, match=message):
        await tool.propose(tool.parse({"values": {"tshirt_size": "M"}, "task_id": task_id}), with_plan)


async def test_finishing_the_task_after_the_hr_change(with_plan, hr):
    await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)
    tool = update_tool(with_plan)
    args = tool.parse({"values": {"tshirt_size": "M", "dietary_requirements": "vegetarian"},
                       "task_id": "personal-details"})

    proposal = await tool.propose(args, with_plan)
    assert proposal.summary == ("I'll update your tshirt size to M and dietary requirements to vegetarian "
                                "in the HR system, and tick off 'Confirm your personal details'. OK?")
    assert proposal.task_id == "personal-details"

    result = await tool.execute(args, with_plan)
    assert result.ok and result.message.endswith("I've also ticked off 'Confirm your personal details'.")
    task = await task_status(with_plan, "personal-details")
    assert task.status is TaskStatus.DONE and task.status_changed_by.kind is ActorKind.AGENT


async def test_a_failed_hr_change_leaves_the_task_open(with_plan, hr):
    await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)
    hr.update_result = ActionResult.failed("I couldn't save that.")
    tool = update_tool(with_plan)
    args = tool.parse({"values": {"tshirt_size": "M", "dietary_requirements": "none"}, "task_id": "personal-details"})
    result = await tool.execute(args, with_plan)
    assert result.status is ActionStatus.FAILED
    assert (await task_status(with_plan, "personal-details")).status is TaskStatus.TODO


async def test_an_hr_adapter_that_raises_is_a_retryable_failure(ctx, hr):
    hr.update_raises = AdapterError("boom")
    tool = update_tool(ctx)
    result = await tool.execute(tool.parse({"values": {"tshirt_size": "M"}}), ctx)
    assert (result.status, result.retryable) == (ActionStatus.FAILED, True)


async def test_task_finished_by_someone_else_before_the_employee_confirmed(with_plan, hr):
    await run(CompleteTask(), {"task_id": "welcome-chat"}, with_plan)
    tool = update_tool(with_plan)
    args = tool.parse({"values": {"tshirt_size": "M", "dietary_requirements": "none"}, "task_id": "personal-details"})
    await tool.propose(args, with_plan)
    await with_plan.onboarding.complete_task("HR-EMP-00001", "personal-details", HR_USER)  # HR, meanwhile

    result = await tool.execute(args, with_plan)
    assert result.status is ActionStatus.FAILED and "already done" in result.message
    assert hr.writes == []


async def test_the_hr_change_stands_if_ticking_off_fails(london_employee, hr):
    class SaveFails(InMemoryPlanStore):
        fail = False

        async def save_plan(self, plan, expected_version, events):
            if self.fail:
                raise PlanStoreError("mongo down")
            await super().save_plan(plan, expected_version, events)

    store = SaveFails()
    ctx = make_context(london_employee, hr=hr, store=store)
    await ctx.onboarding.create_plan(london_employee.id, HR_USER)
    await run(CompleteTask(), {"task_id": "welcome-chat"}, ctx)
    store.fail = True
    tool = update_tool(ctx)
    args = tool.parse({"values": {"tshirt_size": "M", "dietary_requirements": "none"}, "task_id": "personal-details"})
    result = await tool.execute(args, ctx)
    assert result.ok and "couldn't tick off 'Confirm your personal details'" in result.message
    assert hr.writes


# ---- escalate --------------------------------------------------------------------------------------

ESCALATION = {"subject": "Gym membership", "summary": "Does the company pay for gym membership? No policy mentions it."}


async def test_escalation_proposal_shows_the_exact_email(ctx):
    tool = Escalate()
    proposal = await tool.propose(tool.parse(ESCALATION), ctx)
    assert proposal.summary == 'I\'ll email the People Team about "Gym membership". OK?'
    details = {d.label: d.value for d in proposal.details}
    assert details["To"] == "People Team (people@larkspur.example)"
    assert details["Message"] == (
        "Does the company pay for gym membership? No policy mentions it.\n\n"
        "Sent for Priya Shah (priya@larkspur.example) by their onboarding assistant."
    )
    assert (proposal.recipient, proposal.fields) == ("People Team", ())


async def test_escalation_while_email_is_not_connected_gives_the_manual_contact(ctx):
    tool = Escalate()
    result = await tool.execute(tool.parse(ESCALATION), ctx)
    assert result.status is ActionStatus.NOT_CONNECTED
    assert "don't have access to email yet" in result.message
    assert result.message.endswith("drop by their desk on the 2nd floor, Monday to Friday, 9 to 5.")


async def test_escalation_sent(london_employee):
    email = FakeEmail()
    ctx = make_context(london_employee, email=email)
    tool = Escalate()
    result = await tool.execute(tool.parse(ESCALATION), ctx)
    assert result.ok and result.message == (
        "I've sent your question to the People Team. The People Team usually replies within one working day."
    )
    assert email.sent[0].to == ["people@larkspur.example"] and email.sent[0].subject == "Gym membership"


@pytest.mark.parametrize("email", [
    FakeEmail(ActionResult.failed("The email server is busy.", retryable=True)),
    FakeEmail(raises=AdapterError("smtp down")),
])
async def test_escalation_outage_offers_the_manual_contact_and_a_retry(london_employee, email):
    ctx = make_context(london_employee, email=email)
    tool = Escalate()
    result = await tool.execute(tool.parse(ESCALATION), ctx)
    assert result.status is ActionStatus.FAILED and result.retryable
    assert "people@larkspur.example" in result.message
    assert result.message.endswith("I can also try sending it again later.")


async def test_escalation_for_an_employee_without_an_email(austin_contractor):
    ctx = make_context(austin_contractor, hr=FakeHR(austin_contractor))
    tool = Escalate()
    proposal = await tool.propose(tool.parse(ESCALATION), ctx)
    assert {d.label: d.value for d in proposal.details}["Message"].endswith("Sent for Sam Ortega by their onboarding assistant.")
