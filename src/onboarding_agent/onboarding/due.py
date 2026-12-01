"""Due status: how close each unfinished task is to its due date.

Calculated whenever a plan is read, never stored: a stored "overdue" would
need something to update it at midnight, and it could go stale. Reminders built
on this are deferred (TODO.md → Deadline reminders); for now the agent uses it
to answer "what's due?" and HR's view to spot overdue tasks.

"Today" is the date in the company's timezone, not the server's or UTC's:
just after midnight in London it's still yesterday in UTC, and a task due
today would show as due tomorrow.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from onboarding_agent.models.onboarding.plan import PlanTask


class DueStatus(StrEnum):
    UPCOMING = "upcoming"
    DUE_TODAY = "due_today"
    OVERDUE = "overdue"


def today_in(timezone: str, now: datetime) -> date:
    """Today's date in ``timezone`` (an IANA name, already checked when company.yaml loads)."""
    if now.tzinfo is None:
        # A naive time would be read as the server's local time, silently shifting the date.
        raise ValueError("now must be timezone-aware")
    return now.astimezone(ZoneInfo(timezone)).date()


def due_status(task: PlanTask, today: date) -> DueStatus | None:
    """None for finished tasks: nothing is due once a task is done or skipped."""
    if task.is_finished:
        return None
    days_left = (task.due_date - today).days
    if days_left < 0:
        return DueStatus.OVERDUE
    if days_left == 0:
        return DueStatus.DUE_TODAY
    return DueStatus.UPCOMING
