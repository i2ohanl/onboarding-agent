"""The web server. Run it with:

    uv run uvicorn onboarding_agent.api.app:app --reload

Then open http://localhost:8000. Needs MongoDB (``docker compose up -d``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

from onboarding_agent.accounts.invites import InviteError, InviteService
from onboarding_agent.accounts.store import AccountExistsError, MongoAccountStore
from onboarding_agent.adapters.registry import build_hr
from onboarding_agent.api.auth import CurrentAccount, Employee, HRUser, router
from onboarding_agent.config_loader import load_config
from onboarding_agent.models.accounts.account import Role
from onboarding_agent.storage.mongo import connect

PAGES = Path(__file__).parent / "pages"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    company, _ = load_config("config")
    hr = build_hr(company)
    client, db = connect()
    try:
        app.state.accounts = MongoAccountStore(db)
        await app.state.accounts.ensure_ready()
        app.state.invites = InviteService(app.state.accounts, hr)
        yield
    finally:
        await hr.aclose()
        await client.close()


class InviteRequest(BaseModel):
    employee_id: str


def create_app() -> FastAPI:
    app = FastAPI(title="Onboarding agent", lifespan=lifespan)
    app.state.sessions = {}  # cookie token -> Account
    app.include_router(router)

    @app.get("/")
    async def home(account: CurrentAccount) -> Response:
        if account is None:
            return FileResponse(PAGES / "login.html")
        return RedirectResponse("/chat" if Role.EMPLOYEE in account.roles else "/hr")

    @app.get("/set-password")
    async def set_password() -> FileResponse:
        return FileResponse(PAGES / "set-password.html")

    @app.get("/chat")
    async def chat(account: Employee) -> HTMLResponse:
        return _placeholder("Chat", account.email)

    @app.get("/hr")
    async def hr(account: HRUser) -> FileResponse:
        return FileResponse(PAGES / "hr.html")

    @app.post("/api/invites")
    async def invite(body: InviteRequest, account: HRUser) -> dict[str, str]:
        try:
            created = await app.state.invites.invite_employee(body.employee_id.strip())
        except (InviteError, AccountExistsError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"code": created.token}

    return app


def _placeholder(title: str, email: str) -> HTMLResponse:
    """Stands in until the real chat page is built."""
    page = (PAGES / "placeholder.html").read_text()
    return HTMLResponse(page.replace("{title}", title).replace("{email}", escape(email)))


app = create_app()
