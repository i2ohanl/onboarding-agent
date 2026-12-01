"""The conftest guard really blocks the network, so a forgotten mock can't go unnoticed."""

import httpx
import pytest


async def test_unmocked_request_is_blocked():
    async with httpx.AsyncClient() as client:
        with pytest.raises(Exception, match="real network"):
            await client.get("http://example.com")


async def test_localhost_is_blocked_for_ordinary_tests():
    async with httpx.AsyncClient() as client:
        with pytest.raises(Exception, match="real network"):
            await client.get("http://localhost:11434/")


@pytest.mark.integration
async def test_integration_tests_still_cannot_leave_the_machine():
    async with httpx.AsyncClient() as client:
        with pytest.raises(Exception, match="real network"):
            await client.get("http://example.com")
