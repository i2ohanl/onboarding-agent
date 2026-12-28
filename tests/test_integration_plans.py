"""HR's plan pages end to end: the real app, demo config, YAML employees, local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
Uses a throwaway database (via MONGODB_DB) that is dropped afterwards.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

import pytest
from accounts_helpers import make_account
from fastapi.testclient import TestClient

import demo_desk as desk_cli
from onboarding_agent.api.app import create_app
from onboarding_agent.models.accounts.account import Role
from onboarding_agent.onboarding import cli
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parent.parent


@pytest.fixture
def throwaway_db(monkeypatch, tmp_path):
    name = f"test_plans_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("MONGODB_DB", name)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-used")  # the app won't start without one
    # company.yaml's paths are relative to where the app runs: a copy of the repo's config and
    # seed data, so the demo desk's tickets file lands in tmp_path, not in the repo.
    shutil.copytree(ROOT / "config", tmp_path / "config")
    shutil.copytree(ROOT / "seed", tmp_path / "seed")
    monkeypatch.chdir(tmp_path)
    yield
    asyncio.run(_drop(name))


async def _drop(name: str) -> None:
    client, _ = connect({})
    await client.drop_database(name)
    await client.close()


def test_hr_starts_onboarding_and_follows_it(throwaway_db, capsys):
    app = create_app()
    app.state.sessions["anna"] = make_account(email="anna@larkspur.example", roles=(Role.HR,), employee_id=None)
    plan = "/api/plans/HR-EMP-00001"

    def tasks(response):
        assert response.status_code == 200, response.text
        return {t["task"]["task_id"]: t["task"] for t in response.json()["tasks"]}

    with TestClient(app, cookies={"session": "anna"}) as anna:
        started = tasks(anna.post("/api/plans", json={"employee_id": "HR-EMP-00001"}))
        assert len(started) == 9 and started["laptop-setup"]["handoff"]["ticket_id"] == "DESK-1"
        assert tasks(anna.post(f"{plan}/tasks/welcome-chat/complete"))["welcome-chat"]["status"] == "done"
        # IT resolving the laptop ticket in the demo desk completes the task.
        assert desk_cli.main(["resolve", "DESK-1"]) == 0
        laptop = tasks(anna.get(plan))["laptop-setup"]
        assert laptop["status"] == "done" and laptop["status_changed_by"]["kind"] == "system"
        assert len(anna.get("/api/plans").json()) == 1
        assert anna.post("/api/plans", json={"employee_id": "HR-EMP-00001"}).status_code == 400

    capsys.readouterr()
    assert cli.main(["events", "HR-EMP-00001"]) == 0
    history = capsys.readouterr().out
    assert "plan_created" in history and "hr anna@larkspur.example" in history
