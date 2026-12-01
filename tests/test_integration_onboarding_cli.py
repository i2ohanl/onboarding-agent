"""The onboarding CLI end to end: demo config, YAML employees, real local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
Uses a throwaway database (via MONGODB_DB) that is dropped afterwards.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from onboarding_agent.onboarding import cli
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parent.parent


@pytest.fixture
def throwaway_db(monkeypatch):
    name = f"test_onboarding_cli_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("MONGODB_DB", name)
    monkeypatch.chdir(ROOT)  # company.yaml's employees path is relative to the repo root
    yield name


async def _drop(name: str) -> None:
    client, _ = connect({})
    await client.drop_database(name)
    await client.close()


def test_create_complete_show(throwaway_db, capsys):
    import asyncio

    try:
        assert cli.main(["create", "HR-EMP-00001"]) == 0
        assert cli.main(["complete", "HR-EMP-00001", "welcome-chat", "--as", "employee"]) == 0
        assert cli.main(["show", "HR-EMP-00001"]) == 0
        out = capsys.readouterr().out
        assert "created a plan with 9 tasks" in out
        assert "1/9 done" in out and "done (employee HR-EMP-00001)" in out
        # Ticketing is off in the demo config, so the laptop handoff is a problem for HR.
        assert "don't have access to the service desk yet" in out
        assert cli.main(["create", "HR-EMP-00001"]) == 1
    finally:
        asyncio.run(_drop(throwaway_db))
