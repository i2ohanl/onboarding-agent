"""What HR does, from the command line, until the HR portal exists: onboarding plans and account invites.

    uv run python -m onboarding_agent.onboarding.cli create HR-EMP-00001
    uv run python -m onboarding_agent.onboarding.cli show HR-EMP-00001
    uv run python -m onboarding_agent.onboarding.cli complete HR-EMP-00001 welcome-chat --as employee
    uv run python -m onboarding_agent.onboarding.cli skip HR-EMP-00001 read-handbook
    uv run python -m onboarding_agent.onboarding.cli events HR-EMP-00001
    uv run python -m onboarding_agent.onboarding.cli list
    uv run python -m onboarding_agent.onboarding.cli invite HR-EMP-00001
    uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example
    uv run python -m onboarding_agent.onboarding.cli new-code priya.shah@larkspur.example

Acts as HR by default (``--hr-id`` names the HR user; there's no sign-in yet).
``complete --as employee`` plays the new hire marking their own task done.
Needs MongoDB (``docker compose up -d``); no API keys with the demo's YAML HR adapter.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from onboarding_agent.accounts.invites import ACCOUNT_ERRORS, Invite, open_invites
from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.registry import build_hr, build_ticketing
from onboarding_agent.config_loader import ConfigError, load_config
from onboarding_agent.models.core.actor import Actor, ActorKind
from onboarding_agent.models.onboarding.plan import TaskStatus
from onboarding_agent.onboarding.due import DueStatus
from onboarding_agent.onboarding.plan import PlanError
from onboarding_agent.onboarding.service import OnboardingService
from onboarding_agent.onboarding.store import (
    MongoPlanStore,
    PlanExistsError,
    PlanNotFoundError,
    PlanStoreError,
)
from onboarding_agent.onboarding.view import PlanView, TaskView
from onboarding_agent.storage.mongo import connect

# Errors whose message is the whole story; anything else is a bug and keeps its traceback.
EXPECTED = (ConfigError, AdapterError, PlanError, PlanExistsError, PlanNotFoundError, PlanStoreError,
            *ACCOUNT_ERRORS)
INVITE_COMMANDS = {"invite", "invite-hr", "new-code"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onboarding", description="Create and track onboarding plans, and invite people.")
    # Shared by every command, so options can go after the command name too.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config", help="folder with company.yaml and blueprint.yaml")
    common.add_argument("--hr-id", default="cli", help="who you are, as HR (default: cli)")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help: str, *positionals: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help, parents=[common])
        for arg in positionals:
            p.add_argument(arg)
        return p

    command("create", "start onboarding: build the employee's plan", "employee_id")
    command("show", "the plan, refreshed", "employee_id")
    command("complete", "mark a task done", "employee_id", "task_id").add_argument(
        "--as", dest="as_", choices=["hr", "employee"], default="hr",
        help="mark it done as HR (default) or as the employee themselves",
    )
    command("skip", "skip a task (HR only)", "employee_id", "task_id")
    command("events", "what has happened, oldest first", "employee_id")
    command("list", "every plan (not refreshed)")
    command("invite", "create an employee's account", "employee_id").add_argument(
        "--email", help="use this instead of the email in the HR system"
    )
    command("invite-hr", "create an HR account", "email")
    command("new-code", "a new code for someone who forgot their password or whose code expired", "email")
    args = parser.parse_args(argv)

    # Refresh problems (HR or the service desk unreachable) are logged as warnings; show them.
    logging.basicConfig(level=logging.WARNING, format="⚠ %(message)s")
    try:
        return asyncio.run(_run_invite(args) if args.command in INVITE_COMMANDS else _run(args))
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


async def _run(args: argparse.Namespace) -> int:
    hr = Actor(kind=ActorKind.HR, id=args.hr_id)
    async with open_service(args.config) as service:
        if args.command == "create":
            view = await service.create_plan(args.employee_id, hr)
            print(f"✓ created a plan with {len(view.tasks)} tasks\n")
            _print_plan(view)
        elif args.command == "show":
            view = await service.get_plan(args.employee_id)
            if view is None:
                print(f"✗ {args.employee_id} has no onboarding plan (create one with: create {args.employee_id})",
                      file=sys.stderr)
                return 1
            _print_plan(view)
        elif args.command in ("complete", "skip"):
            if args.command == "skip":
                change = await service.skip_task(args.employee_id, args.task_id, hr)
            else:
                actor = Actor(kind=ActorKind.EMPLOYEE, id=args.employee_id) if args.as_ == "employee" else hr
                change = await service.complete_task(args.employee_id, args.task_id, actor)
            task = change.task.task
            if change.changed:
                print(f"✓ {task.title}: {task.status}")
            else:
                print(f"· {task.title} was already {task.status} ({_who(task.status_changed_by)})")
        elif args.command == "events":
            for e in await service.list_events(args.employee_id):
                extra = " ".join(f"{k}={v}" for k, v in e.data.items())
                print(f"{e.at:%Y-%m-%d %H:%M}  {e.type:22} {e.task_id or '':22} {_who(e.actor):18} {extra}")
        else:
            for view in await service.list_plans():
                done = sum(t.task.is_finished for t in view.tasks)
                overdue = sum(t.due_status is DueStatus.OVERDUE for t in view.tasks)
                problems = sum(t.task.problem is not None for t in view.tasks)
                print(f"{view.plan.employee_id:16} starts {view.plan.start_date:%d %b %Y}  "
                      f"{done}/{len(view.tasks)} done  {overdue} overdue  {problems} need attention")
    return 0


async def _run_invite(args: argparse.Namespace) -> int:
    async with open_invites(args.config) as invites:
        if args.command == "invite":
            _print_invite(await invites.invite_employee(args.employee_id, args.email))
        elif args.command == "invite-hr":
            _print_invite(await invites.invite_hr(args.email))
        else:
            _print_invite(await invites.renew(args.email))
    return 0


def _print_invite(invite: Invite) -> None:
    print(f"✓ invite for {invite.account.email} ({', '.join(invite.account.roles)})")
    print(f"  code: {invite.token}")
    print(f"  works once, until {invite.expires_at:%a %d %b %H:%M} UTC")


_MARK = {TaskStatus.DONE: "✓", TaskStatus.SKIPPED: "–", TaskStatus.TODO: "○"}
_DUE = {DueStatus.OVERDUE: "OVERDUE", DueStatus.DUE_TODAY: "due today", DueStatus.UPCOMING: ""}


def _print_plan(view: PlanView) -> None:
    plan = view.plan
    done = sum(t.task.is_finished for t in view.tasks)
    print(f"{plan.employee_id} · starts {plan.start_date:%a %d %b %Y} · today {view.today:%d %b} · "
          f"{done}/{len(view.tasks)} done")
    for tv in view.tasks:
        print(_task_line(tv))


def _task_line(tv: TaskView) -> str:
    t = tv.task
    line = f"  {_MARK[t.status]} {t.task_id:22} {t.title:40} due {t.due_date:%d %b}"
    if t.is_finished:
        return f"{line}  {t.status} ({_who(t.status_changed_by)})"
    notes = [_DUE[tv.due_status]] if tv.due_status and _DUE[tv.due_status] else []
    if tv.blocked:
        notes.append(f"blocked: waiting on {', '.join(tv.waiting_on)}")
    elif t.owner:
        notes.append(f"with {t.owner}" + (f" (ticket {t.handoff.ticket_id})" if t.handoff else ""))
    if t.problem:
        notes.append(f"⚠ {t.problem}")
    return f"{line}  {'  '.join(notes)}".rstrip()


def _who(actor: Actor) -> str:
    return f"{actor.kind} {actor.id}" if actor.id else str(actor.kind)


if __name__ == "__main__":
    raise SystemExit(main())
