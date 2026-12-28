"""Adding a hire from the HR page. Needs an HR account."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from onboarding_agent.api.auth import HRUser
from onboarding_agent.models.accounts.account import normalise_email
from onboarding_agent.models.company.company import EmployeeOptions
from onboarding_agent.models.core.employee import NewEmployee

router = APIRouter(prefix="/api/employees")


@router.get("/options")
async def options(account: HRUser, request: Request) -> EmployeeOptions:
    """The locations and employment types the form offers."""
    return request.app.state.employee_options


@router.post("")
async def add(body: NewEmployee, account: HRUser, request: Request) -> dict[str, str]:
    allowed: EmployeeOptions = request.app.state.employee_options
    for label, value, choices in (("Location", body.location, allowed.location),
                                  ("Employment type", body.employment_type, allowed.employment_type)):
        if choices and value not in choices:
            raise HTTPException(400, f"{label} must be one of: {', '.join(choices)}.")
    try:
        email = normalise_email(body.email)  # the spelling sign-in uses
    except ValueError as exc:
        raise HTTPException(400, f"Please check the email: {exc}.") from exc
    result = await request.app.state.hr.add_employee(body.model_copy(update={"email": email}))
    if not result.ok:
        raise HTTPException(502 if result.retryable else 400, result.message)
    return {"employee_id": result.data["employee_id"], "message": result.message}
