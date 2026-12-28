"""Signing in and out, and who the current request comes from.

Deliberately minimal: who's signed in is a dictionary in memory, so restarting
the server signs everyone out.
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from onboarding_agent.accounts.invites import InviteError
from onboarding_agent.accounts.passwords import PasswordRejected, verify_password
from onboarding_agent.models.accounts.account import Account, Role

COOKIE = "session"
SessionToken = Annotated[str | None, Cookie(alias=COOKIE)]

router = APIRouter(prefix="/api")


class SignIn(BaseModel):
    email: str
    password: str


@router.post("/sign-in", status_code=204)
async def sign_in(body: SignIn, request: Request, response: Response) -> None:
    found = await request.app.state.accounts.find_for_sign_in(body.email)
    if found is None or found.password_hash is None or not await verify_password(body.password, found.password_hash):
        raise HTTPException(401, "That email and password don't match.")
    token = secrets.token_hex(32)
    request.app.state.sessions[token] = found.account
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax")


class SetPassword(BaseModel):
    code: str
    password: str


@router.post("/set-password", status_code=204)
async def set_password(body: SetPassword, request: Request) -> None:
    try:
        await request.app.state.invites.accept(body.code.strip(), body.password)
    except (InviteError, PasswordRejected) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/sign-out", status_code=204)
async def sign_out(request: Request, response: Response, session: SessionToken = None) -> None:
    request.app.state.sessions.pop(session, None)
    response.delete_cookie(COOKIE)


def signed_in(request: Request, session: SessionToken = None) -> Account | None:
    return request.app.state.sessions.get(session)


CurrentAccount = Annotated[Account | None, Depends(signed_in)]


def require(role: Role):
    """The account behind this request, or an error if it may not be here."""

    def check(account: CurrentAccount) -> Account:
        if account is None:
            raise HTTPException(401, "Please sign in.")
        if role not in account.roles:
            raise HTTPException(403, "Your account can't open this.")
        return account

    return check


Employee = Annotated[Account, Depends(require(Role.EMPLOYEE))]
HRUser = Annotated[Account, Depends(require(Role.HR))]
