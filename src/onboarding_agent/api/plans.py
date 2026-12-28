"""HR's view of onboarding plans: start one, read it, mark its tasks done or skip them.

Every route needs an HR account. Plans are org-owned, so HR may see all of them;
nothing here reaches a conversation.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.api.auth import HRUser
from onboarding_agent.models.accounts.account import Account
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.models.core.events import DomainEvent
from onboarding_agent.onboarding.plan import PlanError
from onboarding_agent.onboarding.service import OnboardingService
from onboarding_agent.onboarding.store import PlanExistsError, PlanNotFoundError
from onboarding_agent.onboarding.view import PlanView

router = APIRouter(prefix="/api/plans")


def _service(request: Request) -> OnboardingService:
    return request.app.state.onboarding


Service = Annotated[OnboardingService, Depends(_service)]


class NewPlan(BaseModel):
    employee_id: str


@router.get("")
async def list_plans(account: HRUser, service: Service) -> list[PlanView]:
    return await service.list_plans()


@router.post("")
async def create(body: NewPlan, account: HRUser, service: Service) -> PlanView:
    with _explained():
        return await service.create_plan(body.employee_id.strip(), _actor(account))


@router.get("/{employee_id}")
async def show(employee_id: str, account: HRUser, service: Service) -> PlanView:
    with _explained():
        return await _read(service, employee_id)


@router.get("/{employee_id}/events")
async def history(employee_id: str, account: HRUser, service: Service) -> list[DomainEvent]:
    """Everything that has happened in the plan, oldest first."""
    return await service.list_events(employee_id)


@router.post("/{employee_id}/tasks/{task_id}/complete")
async def complete(employee_id: str, task_id: str, account: HRUser, service: Service) -> PlanView:
    with _explained():
        await service.complete_task(employee_id, task_id, _actor(account))
        return await _read(service, employee_id)


@router.post("/{employee_id}/tasks/{task_id}/skip")
async def skip(employee_id: str, task_id: str, account: HRUser, service: Service) -> PlanView:
    with _explained():
        await service.skip_task(employee_id, task_id, _actor(account))
        return await _read(service, employee_id)


async def _read(service: OnboardingService, employee_id: str) -> PlanView:
    """The whole plan, also after a change: finishing one task can unblock others or open a ticket."""
    view = await service.get_plan(employee_id)
    if view is None:
        raise PlanNotFoundError(employee_id)
    return view


def _actor(account: Account) -> Actor:
    # The email, not the account id: it's what HR recognises when the plan says who did it.
    return Actor(kind=ActorKind.HR, id=account.email)


@contextmanager
def _explained() -> Iterator[None]:
    """Turns the errors whose message is fit to show into responses; anything else stays a 500."""
    try:
        yield
    except PlanNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (PlanError, PlanExistsError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except AdapterError as exc:  # e.g. the HR system is down
        raise HTTPException(502, str(exc)) from exc
