"""The conftest guard really blocks the network, so a forgotten mock can't go unnoticed."""

import httpx
import pytest


async def test_unmocked_request_is_blocked():
    async with httpx.AsyncClient() as client:
        with pytest.raises(Exception, match="real network"):
            await client.get("http://example.com")
