"""Creates HR accounts. Everything else HR does is on the HR page.

    uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example

Stays a command because the first HR account can't be made from a page that needs one.
Needs MongoDB (``docker compose up -d``); no API keys with the demo's YAML HR adapter.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from onboarding_agent.accounts.invites import ACCOUNT_ERRORS, open_invites
from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.config_loader import ConfigError

# Errors whose message is the whole story; anything else is a bug and keeps its traceback.
EXPECTED = (ConfigError, AdapterError, *ACCOUNT_ERRORS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onboarding", description="Create HR accounts.")
    # Shared by every command, so options can go after the command name too.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config", help="folder with company.yaml and blueprint.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    invite = sub.add_parser("invite-hr", help="create an HR account, or a new code for an existing one", parents=[common])
    invite.add_argument("email")
    args = parser.parse_args(argv)

    try:
        return asyncio.run(_invite_hr(args))
    except EXPECTED as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


async def _invite_hr(args: argparse.Namespace) -> int:
    async with open_invites(args.config) as invites:
        invite = await invites.invite_hr(args.email)
    print(f"✓ HR account for {invite.account.email}")
    print(f"  code: {invite.token}")
    print(f"  works once, until {invite.expires_at:%a %d %b %H:%M} UTC; use it on the web app's /set-password page")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
