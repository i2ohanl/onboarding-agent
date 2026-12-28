"""What the HR page doesn't cover: creating HR accounts, and the full history of a plan.

    uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example
    uv run python -m onboarding_agent.onboarding.cli events HR-EMP-00001

Needs MongoDB (``docker compose up -d``); no API keys with the demo's YAML HR adapter.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from onboarding_agent.accounts.invites import ACCOUNT_ERRORS, open_invites
from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.registry import build_hr, build_ticketing
from onboarding_agent.config_loader import ConfigError, load_config
from onboarding_agent.models.core.actor import Actor
from onboarding_agent.onboarding.service import OnboardingService
from onboarding_agent.onboarding.store import MongoPlanStore, PlanStoreError
from onboarding_agent.storage.mongo import connect

# Errors whose message is the whole story; anything else is a bug and keeps its traceback.
EXPECTED = (ConfigError, AdapterError, PlanStoreError, *ACCOUNT_ERRORS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onboarding", description="Create HR accounts, and see a plan's history.")
    # Shared by every command, so options can go after the command name too.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config", help="folder with company.yaml and blueprint.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    events = sub.add_parser("events", help="what has happened in a plan, oldest first", parents=[common])
    events.add_argument("employee_id")
    invite = sub.add_parser("invite-hr", help="create an HR account, or a new code for an existing one", parents=[common])
    invite.add_argument("email")
    args = parser.parse_args(argv)

    try:
        return asyncio.run(_invite_hr(args) if args.command == "invite-hr" else _events(args))
    except EXPECTED as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


@asynccontextmanager
async def open_service(config_dir: str) -> AsyncIterator[OnboardingService]:
    """Everything the service needs, built from config; closed again afterwards."""
    company, blueprint = load_config(config_dir)
    hr, ticketing = build_hr(company), build_ticketing(company)
    client, db = connect()
    try:
        store = MongoPlanStore(client, db)
        await store.ensure_ready()
        yield OnboardingService(
            blueprint=blueprint, hr=hr, ticketing=ticketing, store=store, timezone=company.timezone
        )
    finally:
        await hr.aclose()
        await ticketing.aclose()
        await client.close()


async def _events(args: argparse.Namespace) -> int:
    async with open_service(args.config) as service:
        for e in await service.list_events(args.employee_id):
            extra = " ".join(f"{k}={v}" for k, v in e.data.items())
            print(f"{e.at:%Y-%m-%d %H:%M}  {e.type:22} {e.task_id or '':22} {_who(e.actor):18} {extra}")
    return 0


async def _invite_hr(args: argparse.Namespace) -> int:
    async with open_invites(args.config) as invites:
        invite = await invites.invite_hr(args.email)
    print(f"✓ HR account for {invite.account.email}")
    print(f"  code: {invite.token}")
    print(f"  works once, until {invite.expires_at:%a %d %b %H:%M} UTC; use it on the web app's /set-password page")
    return 0


def _who(actor: Actor) -> str:
    return f"{actor.kind} {actor.id}" if actor.id else str(actor.kind)


if __name__ == "__main__":
    raise SystemExit(main())
