"""Play IT: see and resolve the tickets the onboarding engine opened in the demo service desk.

    uv run python -m onboarding_agent.demo_desk.cli list            # open tickets (--all for resolved too)
    uv run python -m onboarding_agent.demo_desk.cli show DESK-1
    uv run python -m onboarding_agent.demo_desk.cli resolve DESK-1

Works only when ``company.yaml`` uses the ``file`` ticketing adapter. A resolved
ticket completes its onboarding task the next time the plan is read (the
onboarding CLI's ``show``, or the employee's agent).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider, StoredTicket
from onboarding_agent.adapters.registry import build_ticketing
from onboarding_agent.config_loader import ConfigError, load_config

EXPECTED = (ConfigError, AdapterError)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="demo-desk", description="Play the IT service desk in demos.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config", help="folder with company.yaml and blueprint.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="open tickets", parents=[common]).add_argument(
        "--all", action="store_true", help="include resolved tickets"
    )
    sub.add_parser("show", help="one ticket in full", parents=[common]).add_argument("ticket_id")
    sub.add_parser("resolve", help="mark a ticket resolved, as IT", parents=[common]).add_argument("ticket_id")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except EXPECTED as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


def open_desk(config_dir: str) -> FileTicketingProvider:
    company, _ = load_config(config_dir)
    desk = build_ticketing(company)
    if not isinstance(desk, FileTicketingProvider):
        raise ConfigError(
            "the service desk in company.yaml isn't the demo desk (connectors.ticketing must be "
            "enabled with adapter: file), so there are no demo tickets to work on"
        )
    return desk


async def _run(args: argparse.Namespace) -> int:
    desk = open_desk(args.config)
    if args.command == "list":
        tickets = [t for t in await desk.list_tickets() if args.all or t.status == "Open"]
        if not tickets:
            print("No tickets." if args.all else "No open tickets.")
        for t in tickets:
            print(f"{t.id:9} {t.status:9} {t.created_at:%d %b %H:%M}  {t.summary}")
    elif args.command == "show":
        ticket = await desk.get_stored(args.ticket_id)
        if ticket is None:
            return _not_found(args.ticket_id)
        _print_ticket(ticket)
    else:
        resolved = await desk.resolve_ticket(args.ticket_id)
        if resolved is None:
            return _not_found(args.ticket_id)
        ticket, changed = resolved
        if not changed:
            print(f"· {ticket.id} was already resolved")
        else:
            print(f"✓ {ticket.id} resolved: {ticket.summary}")
    return 0


def _not_found(ticket_id: str) -> int:
    print(f"✗ there's no ticket {ticket_id} (see: list --all)", file=sys.stderr)
    return 1


def _print_ticket(t: StoredTicket) -> None:
    print(f"{t.id}  {t.summary}")
    print(f"  status:    {t.status}" + (f" ({t.resolved_at:%d %b %Y %H:%M})" if t.resolved_at else ""))
    print(f"  opened:    {t.created_at:%d %b %Y %H:%M}")
    print(f"  category:  {t.category or '-'}    priority: {t.priority}")
    print(f"  requester: {t.requester_email or '-'}")
    if t.description:
        print()
        for line in t.description.splitlines():
            print(f"  {line}")


if __name__ == "__main__":
    raise SystemExit(main())
