"""The onboarding service: what the agent tools, the HR page's API and the CLI call.

It connects the pieces: reads employees from the HR adapter, opens handoffs
through the ticketing adapter, applies the pure plan logic (plan.py) and saves
through the store. It depends only on interfaces, so the same code runs with
the YAML or Frappe HR adapter, and with or without a service desk.

Every change goes through ``_change``: read the plan, apply a pure function,
save with the version that was read. If someone else saved in between, it
starts again (up to ``MAX_ATTEMPTS``); if the change has meanwhile become a
no-op ("already done by HR"), that's the result, not an error.

Reading a plan refreshes it first (moved start date, resolved tickets,
handoffs not yet opened). An HR or service-desk outage skips that step with a
logged warning and still returns the stored plan: an outage never hides it.
Known gap: two refreshes at once can open two tickets (TODO.md).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import ValidationError

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.hr import HRProvider
from onboarding_agent.adapters.interfaces.ticketing import Ticket, TicketingProvider, TicketRequest
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.core.events import DomainEvent
from onboarding_agent.models.onboarding.blueprint import Blueprint
from onboarding_agent.models.onboarding.plan import Handoff, Plan, PlanTask
from onboarding_agent.onboarding import plan as logic
from onboarding_agent.onboarding.due import today_in
from onboarding_agent.onboarding.plan import ChangeRefused, PlanError
from onboarding_agent.onboarding.store import PlanNotFoundError, PlanStore, VersionConflict
from onboarding_agent.onboarding.view import PlanView, TaskChange, build_view

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
SYSTEM = Actor(kind=ActorKind.SYSTEM)

# A pure change: (current plan, now) -> (new plan, events). See plan.py.
ChangeFn = Callable[[Plan, datetime], logic.Change]


class ConcurrentChangeError(PlanError):
    """Every attempt collided with another change to the same plan."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class OnboardingService:
    def __init__(
        self,
        *,
        blueprint: Blueprint,
        hr: HRProvider,
        ticketing: TicketingProvider,
        store: PlanStore,
        timezone: str,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._blueprint = blueprint
        self._hr = hr
        self._ticketing = ticketing
        self._store = store
        self._timezone = timezone
        self._clock = clock

    # -- creating -------------------------------------------------------------

    async def create_plan(self, employee_id: str, actor: Actor) -> PlanView:
        """Build and save the employee's plan, then open any handoffs that are ready.

        HR being unreachable fails loudly here (AdapterError): there's no plan to
        build without the employee's record.
        """
        employee = await self._hr.get_employee(employee_id)
        if employee is None:
            raise PlanError(f"I can't find {employee_id} in the HR system.")
        plan, events = logic.build_plan(self._blueprint, employee, actor, self._clock())
        await self._store.insert_plan(plan, events)
        plan = await self._open_handoffs(plan, employee)
        return self._view(plan)

    # -- reading --------------------------------------------------------------

    async def get_plan(self, employee_id: str) -> PlanView | None:
        plan = await self._store.get_plan(employee_id)
        if plan is None:
            return None
        if not plan.is_complete:
            plan = await self._refresh(plan)
        return self._view(plan)

    async def list_plans(self) -> list[PlanView]:
        """Every plan, as stored: no refresh, which would call HR once per employee."""
        return [self._view(p) for p in await self._store.list_plans()]

    async def list_events(self, employee_id: str) -> list[DomainEvent]:
        return await self._store.list_events(employee_id)

    # -- changing -------------------------------------------------------------

    async def complete_task(self, employee_id: str, task_id: str, actor: Actor) -> TaskChange:
        return await self._task_change(
            employee_id, task_id, lambda p, now: logic.complete_task(p, task_id, actor, now)
        )

    async def skip_task(self, employee_id: str, task_id: str, actor: Actor) -> TaskChange:
        return await self._task_change(
            employee_id, task_id, lambda p, now: logic.skip_task(p, task_id, actor, now)
        )

    async def _task_change(self, employee_id: str, task_id: str, change: ChangeFn) -> TaskChange:
        plan, changed = await self._change(employee_id, change)
        if changed and logic.ready_handoffs(plan):
            # Finishing this task may have unblocked a handoff.
            employee = await self._employee_or_none(employee_id)
            if employee is not None:
                plan = await self._open_handoffs(plan, employee)
        return TaskChange(task=self._view(plan).task(task_id), changed=changed)

    async def _change(self, employee_id: str, change: ChangeFn) -> tuple[Plan, bool]:
        """Apply ``change`` to the latest plan and save it; retry on a version conflict."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            plan = await self._store.get_plan(employee_id)
            if plan is None:
                raise PlanNotFoundError(employee_id)
            new, events = change(plan, self._clock())
            if not events:
                return plan, False
            try:
                await self._store.save_plan(new, plan.version, events)
            except VersionConflict:
                log.info("plan for %s changed while saving (attempt %d); retrying", employee_id, attempt)
                continue
            return new, True
        raise ConcurrentChangeError(
            "Your plan was being updated by someone else at the same moment, so I couldn't save that. "
            "Please try again."
        )

    # -- refresh --------------------------------------------------------------

    async def _refresh(self, plan: Plan) -> Plan:
        employee = await self._employee_or_none(plan.employee_id)
        if employee is not None and employee.start_date != plan.start_date:
            start = employee.start_date
            plan = await self._try_change(plan, lambda p, now: logic.reschedule(p, start, SYSTEM, now))
        plan = await self._check_tickets(plan)
        if employee is not None:
            # Tickets need the employee's name and email; without HR they open next time.
            plan = await self._open_handoffs(plan, employee)
        return plan

    async def _check_tickets(self, plan: Plan) -> Plan:
        """Mark a handed-off task done when its ticket has been resolved in the service desk."""
        waiting = [t for t in plan.tasks if t.handoff is not None and not t.is_finished]
        for task in waiting:
            assert task.handoff is not None
            try:
                ticket = await self._ticketing.get_ticket(task.handoff.ticket_id)
            except AdapterError as exc:
                log.warning("couldn't check ticket %s for %s: %s", task.handoff.ticket_id, plan.employee_id, exc)
                continue
            if ticket is None:
                log.warning("ticket %s for %s no longer exists in the service desk",
                            task.handoff.ticket_id, plan.employee_id)
                continue
            if ticket.resolved:
                task_id = task.task_id
                plan = await self._try_change(plan, lambda p, now: logic.complete_task(p, task_id, SYSTEM, now))
        return plan

    # -- handoffs -------------------------------------------------------------

    async def _open_handoffs(self, plan: Plan, employee: Employee) -> Plan:
        for task in logic.ready_handoffs(plan):
            result = await self._create_ticket(task, employee)
            task_id = task.task_id
            ticket = _ticket_from(result) if result.ok else None
            if ticket is not None:
                handoff = Handoff(ticket_id=ticket.id, url=ticket.url, opened_at=self._clock())
                plan = await self._try_change(
                    plan, lambda p, now: logic.record_handoff(p, task_id, handoff, SYSTEM, now)
                )
            else:
                message = result.message if not result.ok else (
                    "I opened a ticket but couldn't read its details back, so please check the service desk."
                )
                plan = await self._try_change(
                    plan, lambda p, now: logic.record_handoff_failed(p, task_id, message, SYSTEM, now)
                )
        return plan

    async def _create_ticket(self, task: PlanTask, employee: Employee) -> ActionResult:
        try:
            request = _ticket_request(task, employee)
        except ValidationError:
            log.warning("task %s has invalid ticket params: %s", task.task_id, task.connector_action)
            return ActionResult.failed("I couldn't open a ticket: the ticket settings for this task are invalid.")
        try:
            return await self._ticketing.create_ticket(request)
        except AdapterError as exc:
            # Writes should return a failed ActionResult, but don't let a misbehaving adapter crash a refresh.
            log.warning("create_ticket raised for %s/%s: %s", employee.id, task.task_id, exc)
            return ActionResult.failed("I couldn't reach the service desk to open a ticket.", retryable=True)

    # -- helpers --------------------------------------------------------------

    async def _try_change(self, plan: Plan, change: ChangeFn) -> Plan:
        """A change made by the refresh: if it's refused or keeps colliding, log it and carry on."""
        try:
            new, _ = await self._change(plan.employee_id, change)
        except (ChangeRefused, ConcurrentChangeError) as exc:
            log.warning("refresh of %s skipped a change: %s", plan.employee_id, exc)
            return await self._store.get_plan(plan.employee_id) or plan
        return new

    async def _employee_or_none(self, employee_id: str) -> Employee | None:
        try:
            employee = await self._hr.get_employee(employee_id)
        except AdapterError as exc:
            log.warning("couldn't read %s from the HR system: %s", employee_id, exc)
            return None
        if employee is None:
            log.warning("%s has a plan but isn't in the HR system", employee_id)
        return employee

    def _view(self, plan: Plan) -> PlanView:
        return build_view(plan, today_in(self._timezone, self._clock()))


def _ticket_request(task: PlanTask, employee: Employee) -> TicketRequest:
    """The ticket for a handoff: the blueprint's params, plus who it's for and when it's needed."""
    assert task.connector_action is not None
    params = task.connector_action.params
    summary = params.get("summary") or task.title
    description = (
        f"Onboarding task '{task.title}' for {employee.name} ({employee.role}, {employee.location}), "
        f"starting {employee.start_date:%d %B %Y}. Needed by {task.due_date:%d %B %Y}."
    )
    if task.description:
        description += f"\n\n{task.description}"
    return TicketRequest(
        summary=f"{summary}: {employee.name}",
        description=description,
        requester_email=employee.email,
        category=params.get("category"),
        priority=params.get("priority", "normal"),
    )


def _ticket_from(result: ActionResult) -> Ticket | None:
    """``create_ticket`` puts the created Ticket in ``data['ticket']``; None if it didn't."""
    try:
        return Ticket.model_validate(result.data["ticket"])
    except (KeyError, ValidationError):
        log.warning("create_ticket succeeded but returned no usable ticket: %s", result.data)
        return None
