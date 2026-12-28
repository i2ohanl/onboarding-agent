"""The MongoDB HR adapter against the real local MongoDB.

Opt-in: ``docker compose up -d`` then ``uv run pytest -m integration``.
"""

import asyncio
import uuid
from datetime import date

import pytest

from onboarding_agent.adapters.base import ActionStatus, AdapterError
from onboarding_agent.adapters.providers.mongo_hr import EMPLOYEES, MongoHRProvider, MongoHRSettings
from onboarding_agent.models.core.employee import NewEmployee
from onboarding_agent.storage.mongo import connect

pytestmark = pytest.mark.integration

PRIYA = """\
employees:
  - id: HR-EMP-00001
    name: Priya Shah
    role: Data Analyst
    location: London
    employment_type: full_time
    start_date: 2027-01-04
    custom_fields: {dietary_requirements: vegetarian}
    leave_balances:
      - {leave_type: Annual Leave, allocated: 25, taken: 0, pending_approval: 0, remaining: 25}
"""
SAM = PRIYA.removeprefix("employees:\n").replace("HR-EMP-00001", "HR-EMP-00003").replace("Priya Shah", "Sam Ortega")


@pytest.fixture
async def database():
    client, _ = connect({})
    db = client[f"test_mongo_hr_{uuid.uuid4().hex[:8]}"]
    yield db
    await client.drop_database(db.name)
    await client.close()


@pytest.fixture
def start(database, tmp_path):
    """A freshly started adapter: calling it again is an app restart."""
    seed = tmp_path / "employees.yaml"

    def start(text=PRIYA):
        seed.write_text(text)
        settings = MongoHRSettings(seed_path=str(seed), writable_fields=["tshirt_size", "email", "name"],
                                   id_prefix="HR-EMP-")
        return MongoHRProvider(settings, database.client, database)

    return start


async def test_starts_with_the_people_in_the_file(start):
    hr = start()
    employee = await hr.get_employee("HR-EMP-00001")
    assert employee.name == "Priya Shah" and employee.start_date == date(2027, 1, 4)
    assert employee.custom_fields == {"dietary_requirements": "vegetarian"}
    [balance] = await hr.get_leave_balances("HR-EMP-00001", date(2027, 1, 4))
    assert balance.remaining == 25
    assert await hr.get_employee("HR-EMP-99999") is None
    assert await hr.get_leave_balances("HR-EMP-99999", date(2027, 1, 4)) == []


async def test_updates_survive_a_restart_and_the_file_never_undoes_them(start):
    result = await start().update_employee("HR-EMP-00001", {"tshirt_size": "M", "email": "priya@larkspur.example"})
    assert result.ok and result.message == "I've updated tshirt size and email in the HR system."
    restarted = start(PRIYA.replace("Data Analyst", "Changed in the file") + SAM)
    priya = await restarted.get_employee("HR-EMP-00001")
    assert priya.email == "priya@larkspur.example" and priya.role == "Data Analyst"
    assert priya.custom_fields == {"dietary_requirements": "vegetarian", "tshirt_size": "M"}
    assert (await restarted.get_employee("HR-EMP-00003")).name == "Sam Ortega"  # new in the file, so added


async def test_two_apps_starting_at_once_add_everyone_once(start, database):
    await asyncio.gather(*(start().get_employee("HR-EMP-00001") for _ in range(5)))
    assert await database[EMPLOYEES].count_documents({}) == 1


@pytest.mark.parametrize("employee_id, fields, said", [
    ("HR-EMP-99999", {"tshirt_size": "M"}, "couldn't find your record"),
    ("HR-EMP-00001", {}, "nothing to update"),
    ("HR-EMP-00001", {"salary": 1, "tshirt_size": "M"}, "not allowed to change salary"),
    ("HR-EMP-00001", {"name": "", "tshirt_size": "M"}, "can't save that value for name"),
])
async def test_refused_updates_change_nothing(start, employee_id, fields, said):
    hr = start()
    before = await hr.get_employee("HR-EMP-00001")
    result = await hr.update_employee(employee_id, fields)
    assert result.status is ActionStatus.FAILED and said in result.message
    assert await hr.get_employee("HR-EMP-00001") == before


def hire(**changes):
    return NewEmployee(**({"name": "Jo Bloggs", "email": "jo@larkspur.example", "role": "Designer", "location": "London",
                           "employment_type": "part_time", "start_date": "2027-02-01"} | changes))


async def test_a_new_hire_gets_the_next_number_and_survives_a_restart(start):
    result = await start(PRIYA + SAM).add_employee(hire(manager_id="HR-EMP-00001"))
    assert result.ok and result.message == "I've added Jo Bloggs as HR-EMP-00004."
    jo = await start().get_employee(result.data["employee_id"])
    assert (jo.id, jo.name, jo.start_date, jo.manager_id) == (
        "HR-EMP-00004", "Jo Bloggs", date(2027, 2, 1), "HR-EMP-00001")


async def test_hires_added_at_once_get_different_numbers(start):
    hr = start()
    results = await asyncio.gather(*(hr.add_employee(hire(email=f"{i}@larkspur.example")) for i in range(5)))
    assert sorted(r.data["employee_id"] for r in results) == [f"HR-EMP-0000{n}" for n in range(2, 7)]


@pytest.mark.parametrize("changes, said", [
    ({"email": "new@larkspur.example", "manager_id": "HR-EMP-99999"}, "can't find a manager with the ID HR-EMP-99999"),
    ({}, "jo@larkspur.example is already in the HR records"),
])
async def test_refused_hires_are_not_added(start, database, changes, said):
    hr = start()
    await hr.add_employee(hire())
    result = await hr.add_employee(hire(**changes))
    assert not result.ok and said in result.message
    assert await database[EMPLOYEES].count_documents({}) == 2  # Priya and the first Jo


async def test_a_damaged_record_is_reported(start, database):
    hr = start()
    await hr.get_employee("HR-EMP-00001")
    await database[EMPLOYEES].update_one({"_id": "HR-EMP-00001"}, {"$unset": {"role": ""}})
    with pytest.raises(AdapterError, match="HR-EMP-00001 is damaged"):
        await hr.get_employee("HR-EMP-00001")
