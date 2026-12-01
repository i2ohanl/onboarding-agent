"""Fakes shared by the onboarding tests (no MongoDB).

``InMemoryPlanStore`` follows the same rules as ``MongoPlanStore``: the same
contract tests run against both (test_onboarding_store.py and
test_integration_onboarding_store.py), so the fake can't drift from the real thing.
"""

from __future__ import annotations

from onboarding_agent.models.core.events import DomainEvent
from onboarding_agent.models.onboarding.plan import Plan
from onboarding_agent.onboarding.store import (
    PlanExistsError,
    PlanNotFoundError,
    VersionConflict,
    check_new_version,
)


class InMemoryPlanStore:
    def __init__(self) -> None:
        # Plans and events are frozen models, so keeping the objects themselves is safe.
        self.plans: dict[str, Plan] = {}
        self.events: list[DomainEvent] = []

    async def insert_plan(self, plan: Plan, events: list[DomainEvent]) -> None:
        if plan.employee_id in self.plans:
            raise PlanExistsError(plan.employee_id)
        self.plans[plan.employee_id] = plan
        self.events += events

    async def save_plan(self, plan: Plan, expected_version: int, events: list[DomainEvent]) -> None:
        check_new_version(plan, expected_version)
        current = self.plans.get(plan.employee_id)
        if current is None:
            raise PlanNotFoundError(plan.employee_id)
        if current.version != expected_version:
            raise VersionConflict(f"the plan for {plan.employee_id} changed since version {expected_version}")
        self.plans[plan.employee_id] = plan
        self.events += events

    async def get_plan(self, employee_id: str) -> Plan | None:
        return self.plans.get(employee_id)

    async def list_plans(self) -> list[Plan]:
        return [self.plans[k] for k in sorted(self.plans)]

    async def list_events(self, employee_id: str) -> list[DomainEvent]:
        # sorted() is stable, so events sharing a timestamp keep the order they were saved in.
        return sorted((e for e in self.events if e.employee_id == employee_id), key=lambda e: e.at)
