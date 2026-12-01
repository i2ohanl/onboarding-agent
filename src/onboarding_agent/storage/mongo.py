"""MongoDB connection, configured from the environment.

The address differs between a laptop (``localhost``, MongoDB in Docker) and
Docker Compose (the ``mongodb`` service), while company config doesn't, so it
comes from ``MONGODB_URI`` / ``MONGODB_DB``. The defaults match
``docker compose up`` on a developer's machine.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

URI_ENV = "MONGODB_URI"
DB_ENV = "MONGODB_DB"
# directConnection: atlas-local is a one-node replica set that advertises its container
# hostname, which isn't resolvable from the host; connect to the given address as-is.
DEFAULT_URI = "mongodb://localhost:27017/?directConnection=true"
DEFAULT_DB = "onboarding_agent"
TRANSACTION_TIMEOUT_S = 30


def connect(env: Mapping[str, str] | None = None) -> tuple[AsyncMongoClient[dict[str, Any]], AsyncDatabase[dict[str, Any]]]:
    env = os.environ if env is None else env
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
        env.get(URI_ENV) or DEFAULT_URI,
        # Fail in seconds with a clear error if MongoDB isn't running, not after the 30s default.
        serverSelectionTimeoutMS=5000,
        tz_aware=True,
    )
    return client, client[env.get(DB_ENV) or DEFAULT_DB]
