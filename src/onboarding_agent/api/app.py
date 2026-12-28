"""The web server. Run it with:

    uv run uvicorn onboarding_agent.api.app:app --reload

Then open http://localhost:8000. Needs MongoDB (``docker compose up -d``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from onboarding_agent.accounts.store import MongoAccountStore
from onboarding_agent.api.auth import CurrentAccount, Employee, HRUser, router
from onboarding_agent.models.accounts.account import Role
from onboarding_agent.storage.mongo import connect

PAGES = Path(__file__).parent / "pages"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    client, db = connect()
    try:
        app.state.accounts = MongoAccountStore(db)
        await app.state.accounts.ensure_ready()
        yield
    finally:
        await client.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Onboarding agent", lifespan=lifespan)
    app.state.sessions = {}  # cookie token -> Account
    app.include_router(router)

    @app.get("/")
    async def home(account: CurrentAccount) -> Response:
        if account is None:
            return FileResponse(PAGES / "login.html")
        return RedirectResponse("/chat" if Role.EMPLOYEE in account.roles else "/hr")

    @app.get("/chat")
    async def chat(account: Employee) -> HTMLResponse:
        return _placeholder("Chat", account.email)

    @app.get("/hr")
    async def hr(account: HRUser) -> HTMLResponse:
        return _placeholder("HR portal", account.email)

    return app


def _placeholder(title: str, email: str) -> HTMLResponse:
    """Stands in until the real chat and HR pages are built."""
    page = (PAGES / "placeholder.html").read_text()
    return HTMLResponse(page.replace("{title}", title).replace("{email}", escape(email)))


app = create_app()
