"""What every PlanStore must do. Subclassed by a test file per store, which provides
a ``store`` fixture (in-memory fake, or MongoDB for the opt-in integration run)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import Actor, ActorKind, Blueprint, EventType, Handoff, Plan
from onboarding_agent.onboarding.plan import build_plan, complete_task, record_handoff, skip_task
from onboarding_agent.onboarding.store import PlanExistsError, PlanNotFoundError, VersionConflict

BLUEPRINT = load_yaml_model(Path(__file__).parent.parent / "config" / "blueprint.yaml", Blueprint)
# Whole milliseconds: MongoDB stores timestamps to the millisecond.
NOW = datetime(2026, 11, 20, 9, 0, 0, 123000, tzinfo=UTC)
LATER = NOW + timedelta(minutes=5)
HR = Actor(kind=ActorKind.HR, id="hr-anna")
SYSTEM = Actor(kind=ActorKind.SYSTEM)


class StoreContract:
    @pytest.fixture
    async def created(self, store, london_employee):
        plan, events = build_plan(BLUEPRINT, london_employee, HR, NOW)
        await store.insert_plan(plan, events)
        return plan

    async def test_saved_plan_reads_back_identical(self, store, created):
        # Includes a handoff (nested timestamps) so every kind of value round-trips.
        handoff = Handoff(ticket_id="IT-482", url="https://desk.example/IT-482", opened_at=LATER)
        changed, events = record_handoff(created, "laptop-setup", handoff, SYSTEM, LATER)
        await store.save_plan(changed, created.version, events)
        assert await store.get_plan(created.employee_id) == changed

    async def test_unknown_plan_is_none(self, store):
        assert await store.get_plan("HR-EMP-99999") is None

    async def test_second_plan_for_the_same_employee_is_refused(self, store, created, london_employee):
        again, events = build_plan(BLUEPRINT, london_employee, HR, LATER)
        with pytest.raises(PlanExistsError, match="already has an onboarding plan"):
            await store.insert_plan(again, events)
        assert await store.get_plan(created.employee_id) == created
        assert len(await store.list_events(created.employee_id)) == 1  # the second plan_created wasn't saved

    async def test_stale_version_writes_nothing(self, store, created):
        first, first_events = complete_task(created, "welcome-chat", HR, LATER)
        await store.save_plan(first, created.version, first_events)
        # A second change built from the same (now stale) read:
        second, second_events = skip_task(created, "read-handbook", HR, LATER)
        with pytest.raises(VersionConflict):
            await store.save_plan(second, created.version, second_events)
        assert await store.get_plan(created.employee_id) == first
        types = [e.type for e in await store.list_events(created.employee_id)]
        assert types == [EventType.PLAN_CREATED, EventType.TASK_COMPLETED]  # no task_skipped

    async def test_saving_a_plan_that_does_not_exist_is_refused(self, store, london_employee):
        plan, _ = build_plan(BLUEPRINT, london_employee, HR, NOW)
        changed, events = complete_task(plan, "welcome-chat", HR, LATER)
        with pytest.raises(PlanNotFoundError):
            await store.save_plan(changed, plan.version, events)

    async def test_version_must_go_up_by_exactly_one(self, store, created):
        with pytest.raises(ValueError, match="doesn't follow"):
            await store.save_plan(created, created.version, [])

    async def test_events_come_back_oldest_first_in_saved_order(self, store, created):
        plan = created
        for task in plan.tasks[:-1]:
            changed, events = skip_task(plan, task.task_id, HR, LATER)
            await store.save_plan(changed, plan.version, events)
            plan = changed
        changed, events = complete_task(plan, plan.tasks[-1].task_id, HR, LATER)
        await store.save_plan(changed, plan.version, events)

        stored = await store.list_events(created.employee_id)
        assert stored[0].type is EventType.PLAN_CREATED
        # Same timestamp, saved in this order: the completion, then onboarding finished.
        assert [e.type for e in stored[-2:]] == [EventType.TASK_COMPLETED, EventType.ONBOARDING_COMPLETED]
        assert stored[-1] == events[-1]

    async def test_events_are_per_employee(self, store, created, austin_contractor):
        other, events = build_plan(BLUEPRINT, austin_contractor, HR, NOW)
        await store.insert_plan(other, events)
        assert {e.employee_id for e in await store.list_events(created.employee_id)} == {created.employee_id}

    async def test_list_plans_is_sorted_by_employee(self, store, created, austin_contractor):
        other, events = build_plan(BLUEPRINT, austin_contractor, HR, NOW)
        await store.insert_plan(other, events)
        plans: list[Plan] = await store.list_plans()
        assert [p.employee_id for p in plans] == sorted([created.employee_id, other.employee_id])
