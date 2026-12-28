"""The web server. Run it with:

    uv run --env-file .env uvicorn onboarding_agent.api.app:app --reload

Then open http://localhost:8000. Needs MongoDB (``docker compose up -d``) and
ANTHROPIC_API_KEY to start, and Ollama for the chat's policy answers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel

from onboarding_agent.accounts.invites import InviteError, InviteService
from onboarding_agent.accounts.store import AccountExistsError, MongoAccountStore
from onboarding_agent.adapters.registry import build_hr
from onboarding_agent.agent.wiring import open_agent
from onboarding_agent.api import auth, chat, employees, plans
from onboarding_agent.api.auth import CurrentAccount, Employee, HRUser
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
        app.state.hr = hr
        app.state.employee_options = company.employee_options
        async with open_agent("config") as runtime:
            app.state.chat = chat.Chat(runtime.agent, runtime.conversations)
            app.state.onboarding = runtime.onboarding
            yield
    finally:
        await hr.aclose()
        await client.close()


class InviteRequest(BaseModel):
    employee_id: str


def create_app() -> FastAPI:
    app = FastAPI(title="Onboarding agent", lifespan=lifespan)
    app.state.sessions = {}  # cookie token -> Account
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(plans.router)
    app.include_router(employees.router)

    @app.get("/")
    async def home(account: CurrentAccount) -> Response:
        if account is None:
            return FileResponse(PAGES / "login.html")
        return RedirectResponse("/chat" if Role.EMPLOYEE in account.roles else "/hr")

    @app.get("/set-password")
    async def set_password() -> FileResponse:
        return FileResponse(PAGES / "set-password.html")

    @app.get("/chat")
    async def chat_page(account: Employee) -> FileResponse:
        return FileResponse(PAGES / "chat.html")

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


app = create_app()
