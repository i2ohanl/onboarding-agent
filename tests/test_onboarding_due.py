from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from onboarding_agent.models import Actor, ActorKind, PlanTask, TaskStatus
from onboarding_agent.onboarding.due import DueStatus, due_status, today_in

DUE = date(2027, 1, 4)


def _task(status: str = "todo") -> PlanTask:
    return PlanTask(
        task_id="bank-details", title="Add your bank details", mode="agent_guides",
        deadline_offset_days=3, due_date=DUE, status=status,
        status_changed_at=datetime(2026, 12, 1, tzinfo=UTC), status_changed_by=Actor(kind=ActorKind.SYSTEM),
    )


@pytest.mark.parametrize("days_before_due,expected", [
    (10, DueStatus.UPCOMING),
    (1, DueStatus.UPCOMING),
    (0, DueStatus.DUE_TODAY),
    (-1, DueStatus.OVERDUE),
    (-30, DueStatus.OVERDUE),
])
def test_due_status_by_days_left(days_before_due, expected):
    assert due_status(_task(), DUE - timedelta(days=days_before_due)) is expected


@pytest.mark.parametrize("status", [TaskStatus.DONE, TaskStatus.SKIPPED])
def test_finished_tasks_are_never_due(status):
    assert due_status(_task(status), DUE + timedelta(days=5)) is None


def test_today_is_the_company_date_not_utc():
    # 03:00 UTC on 4 Jan is still 21:00 on 3 Jan in Austin (Chicago time).
    now = datetime(2027, 1, 4, 3, 0, tzinfo=UTC)
    assert today_in("UTC", now) == date(2027, 1, 4)
    assert today_in("America/Chicago", now) == date(2027, 1, 3)


def test_london_summer_time_shifts_the_date():
    # 23:30 UTC on 30 June is 00:30 on 1 July in London (BST, UTC+1).
    now = datetime(2027, 6, 30, 23, 30, tzinfo=UTC)
    assert today_in("Europe/London", now) == date(2027, 7, 1)


def test_now_in_another_offset_is_converted():
    now = datetime(2027, 1, 4, 1, 0, tzinfo=timezone(timedelta(hours=5)))  # 20:00 UTC on 3 Jan
    assert today_in("Europe/London", now) == date(2027, 1, 3)


def test_naive_now_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        today_in("Europe/London", datetime(2027, 1, 4, 9, 0))
