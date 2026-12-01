import shutil
from pathlib import Path

import pytest

from onboarding_agent.adapters.interfaces.ticketing import TicketRequest
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider, FileTicketingSettings
from onboarding_agent.demo_desk import cli

ROOT = Path(__file__).parent.parent


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """The demo config, run from a temp folder so the tickets file lands there, not in the repo."""
    shutil.copytree(ROOT / "config", tmp_path / "config")
    monkeypatch.chdir(tmp_path)
    return tmp_path / "config"


async def _open_one(tmp_path) -> None:
    desk = FileTicketingProvider(FileTicketingSettings(path=str(tmp_path / "var" / "demo-tickets.json")))
    await desk.create_ticket(TicketRequest(summary="New starter laptop: Priya Shah", description="Needed soon.",
                                           requester_email="priya@larkspur.example", category="hardware"))


def test_list_show_resolve(config_dir, tmp_path, capsys):
    assert cli.main(["list"]) == 0
    assert "No open tickets." in capsys.readouterr().out

    import asyncio
    asyncio.run(_open_one(tmp_path))

    assert cli.main(["list"]) == 0
    assert "DESK-1" in capsys.readouterr().out
    assert cli.main(["show", "DESK-1"]) == 0
    out = capsys.readouterr().out
    assert "priya@larkspur.example" in out and "Needed soon." in out

    assert cli.main(["resolve", "DESK-1"]) == 0
    assert "✓ DESK-1 resolved" in capsys.readouterr().out
    assert cli.main(["resolve", "DESK-1"]) == 0
    assert "already resolved" in capsys.readouterr().out

    assert cli.main(["list"]) == 0
    assert "No open tickets." in capsys.readouterr().out
    assert cli.main(["list", "--all"]) == 0
    assert "Resolved" in capsys.readouterr().out


def test_unknown_ticket(config_dir, capsys):
    assert cli.main(["show", "DESK-9"]) == 1
    assert cli.main(["resolve", "DESK-9"]) == 1
    assert "there's no ticket DESK-9" in capsys.readouterr().err


def test_broken_file_is_reported_not_a_traceback(config_dir, tmp_path, capsys):
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "demo-tickets.json").write_text("not json {")
    assert cli.main(["list"]) == 1
    assert "isn't valid JSON" in capsys.readouterr().err


def test_refuses_when_the_desk_is_not_the_demo_desk(config_dir, capsys):
    company = config_dir / "company.yaml"
    text = company.read_text()
    company.write_text(text.replace("    enabled: true\n    adapter: file\n    settings:\n      path: var/demo-tickets.json\n",
                                    "    enabled: false\n"))
    assert cli.main(["list"]) == 1
    assert "isn't the demo desk" in capsys.readouterr().err
