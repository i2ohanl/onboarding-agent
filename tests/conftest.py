"""Shared fixtures, plus a guard that keeps every test off the real network."""

import socket
from datetime import date

import pytest

from onboarding_agent.models import Employee


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex
_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection


@pytest.fixture(autouse=True)
def no_network(monkeypatch, request):
    """Fail any test that tries to open a real connection (CLAUDE.md: no live network calls).

    respx and the fake LLM client intercept before a socket is ever opened, so
    mocked tests are unaffected; a test that forgot its mock fails here, loudly,
    instead of quietly trying to reach a real host. Local socketpairs (the asyncio
    event loop uses one) don't call connect, so they keep working.

    Opt-in ``integration`` tests may reach services on this machine, and nothing else.
    """
    local_ok = request.node.get_closest_marker("integration") is not None

    def check(host):
        if isinstance(host, bytes):  # asyncio/httpx resolve b"localhost"
            host = host.decode(errors="replace")
        if not (local_ok and host in LOCAL_HOSTS):
            raise RuntimeError("a test tried to use the real network; mock it with respx")

    def host(address):
        return address[0] if isinstance(address, tuple) else address

    def connect(sock, address):
        check(host(address))
        return _REAL_CONNECT(sock, address)

    def connect_ex(sock, address):
        check(host(address))
        return _REAL_CONNECT_EX(sock, address)

    def getaddrinfo(hostname, *args, **kwargs):
        check(hostname)
        return _REAL_GETADDRINFO(hostname, *args, **kwargs)

    def create_connection(address, *args, **kwargs):
        check(host(address))
        return _REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)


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
