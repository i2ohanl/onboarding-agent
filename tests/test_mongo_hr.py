"""The MongoDB HR adapter's failure paths, offline. What it stores is tested in test_integration_mongo_hr.py."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.providers.mongo_hr import MongoHRProvider, MongoHRSettings
from onboarding_agent.models.core.employee import NewEmployee


def provider(seed_path=None):
    """An adapter whose database is down."""
    down = AsyncMock(side_effect=PyMongoError("connection refused at 10.0.0.1"))
    db = MagicMock()
    db.__getitem__.return_value = MagicMock(find_one=down, bulk_write=down, update_one=down)
    settings = MongoHRSettings(seed_path=seed_path, writable_fields=["tshirt_size"])
    return MongoHRProvider(settings, MagicMock(), db)


async def test_an_outage_is_said_plainly(tmp_path):
    seed = tmp_path / "employees.yaml"
    seed.write_text("employees: [{id: A, name: A, role: A, location: A, employment_type: A, start_date: 2027-01-04}]")
    for hr in (provider(), provider(str(seed))):  # fails on the read, fails on adding the file's people
        with pytest.raises(AdapterError, match="^The employee records can't be reached right now.$"):
            await hr.get_employee("A")
        result = await hr.update_employee("A", {"tshirt_size": "M"})
        assert not result.ok and result.retryable and "nothing was changed" in result.message
        result = await hr.add_employee(NewEmployee(name="B", email="b@x.example", role="B", location="B",
                                                   employment_type="B", start_date="2027-02-01"))
        assert not result.ok and result.retryable and "nobody was added" in result.message


@pytest.mark.parametrize("text, error", [(None, "not found"), ("employees: [oops", "not valid YAML"),
                                         ("employees: [{id: A, nmae: A}]", "nmae")])
async def test_a_broken_seed_file_fails_loudly(tmp_path, text, error):
    seed = tmp_path / "employees.yaml"
    if text:
        seed.write_text(text)
    with pytest.raises(AdapterError, match=error):
        await provider(str(seed)).get_employee("A")


def test_settings_reject_typos():
    with pytest.raises(ValidationError, match="seed_pth"):
        MongoHRSettings(seed_pth="x.yaml")
