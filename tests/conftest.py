"""Shared fixtures, plus a guard that keeps every test off the real network."""

import socket
from datetime import date

import pytest

from onboarding_agent.models import Employee


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that tries to open a real connection (CLAUDE.md: no live network calls).

    respx and the fake LLM client intercept before a socket is ever opened, so
    mocked tests are unaffected; a test that forgot its mock fails here, loudly,
    instead of quietly trying to reach a real host. Local socketpairs (the asyncio
    event loop uses one) don't call connect, so they keep working.
    """

    def refuse(*args, **kwargs):
        raise RuntimeError("a test tried to use the real network; mock it with respx")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def london_employee() -> Employee:
    return Employee(
        id="HR-EMP-00001", name="Priya Shah", email="priya@larkspur.example", role="Data Analyst",
        location="London", employment_type="full_time", start_date=date(2026, 12, 1), manager_id="HR-EMP-00002",
    )


@pytest.fixture
def austin_contractor() -> Employee:
    return Employee(
        id="HR-EMP-00003", name="Sam Ortega", role="Data Engineer",
        location="Austin", employment_type="contractor", start_date=date(2026, 12, 1),
    )
