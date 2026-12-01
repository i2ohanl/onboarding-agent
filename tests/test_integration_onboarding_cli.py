"""The onboarding CLI end to end: demo config, YAML employees, real local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
Uses a throwaway database (via MONGODB_DB) that is dropped afterwards.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from onboarding_agent.demo_desk import cli as desk_cli
from onboarding_agent.onboarding import cli
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parent.parent


@pytest.fixture
def throwaway_db(monkeypatch, tmp_path):
    name = f"test_onboarding_cli_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("MONGODB_DB", name)
    # company.yaml's paths are relative to where the app runs: a copy of the repo's config and
    # seed data, so the demo desk's tickets file lands in tmp_path, not in the repo.
    shutil.copytree(ROOT / "config", tmp_path / "config")
    shutil.copytree(ROOT / "seed", tmp_path / "seed")
    monkeypatch.chdir(tmp_path)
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
        # The demo desk opened the laptop ticket; IT resolving it completes the task.
        assert "with IT Service Desk (ticket DESK-1)" in out
        assert desk_cli.main(["resolve", "DESK-1"]) == 0
        assert cli.main(["show", "HR-EMP-00001"]) == 0
        out = capsys.readouterr().out
        assert "2/9 done" in out and "done (system)" in out
        assert cli.main(["create", "HR-EMP-00001"]) == 1
    finally:
        asyncio.run(_drop(throwaway_db))
