import httpx
import pytest
from accounts_helpers import NOW, InMemoryAccountStore, make_account
from onboarding_helpers import FakeHR

from onboarding_agent.accounts.invites import InviteService
from onboarding_agent.accounts.passwords import hash_password
from onboarding_agent.api.app import create_app
from onboarding_agent.models.accounts.account import Role

GOOD = "correct horse battery"
PRIYA = "priya.shah@larkspur.example"
ANNA = "anna@larkspur.example"


@pytest.fixture
async def browser(london_employee):
    """Keeps cookies between requests. Priya is an employee, Anna is HR, Sam hasn't set a password."""
    store = InMemoryAccountStore()
    password_hash = await hash_password(GOOD)
    for email, role, employee_id in ((PRIYA, Role.EMPLOYEE, "HR-EMP-00001"), (ANNA, Role.HR, None),
                                     ("sam@larkspur.example", Role.EMPLOYEE, "HR-EMP-00003")):
        account = make_account(email=email, roles=(role,), employee_id=employee_id, created_at=NOW)
        await store.insert(account)
        if not email.startswith("sam"):
            store.hashes[account.id] = password_hash
    app = create_app()
    app.state.accounts = store
    app.state.invites = InviteService(store, FakeHR(london_employee.model_copy(update={"email": PRIYA})))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        yield client


async def sign_in(browser, email, password=GOOD):
    return await browser.post("/api/sign-in", json={"email": email, "password": password})


@pytest.mark.parametrize("email, own, other", [(PRIYA, "/chat", "/hr"), (ANNA, "/hr", "/chat")])
async def test_each_role_lands_on_its_own_page_and_cannot_open_the_other(browser, email, own, other):
    assert (await sign_in(browser, email)).status_code == 204
    assert (await browser.get("/")).headers["location"] == own
    page = await browser.get(own)
    assert page.status_code == 200 and "Sign out" in page.text
    assert (await browser.get(other)).status_code == 403


@pytest.mark.parametrize("email, password", [
    (PRIYA, "wrong password"), ("nobody@larkspur.example", GOOD), ("not an email", GOOD), ("sam@larkspur.example", GOOD),
])
async def test_a_failed_sign_in_always_says_the_same(browser, email, password):
    response = await sign_in(browser, email, password)
    assert response.status_code == 401 and response.json()["detail"] == "That email and password don't match."
    assert not browser.cookies


async def test_signed_out_visitors_get_the_login_page_and_nothing_else(browser):
    assert "<h1>Sign in</h1>" in (await browser.get("/")).text
    assert (await browser.get("/chat")).status_code == 401
    browser.cookies.set("session", "made-up")
    assert (await browser.get("/chat")).status_code == 401


async def test_signing_out_ends_the_session(browser):
    await sign_in(browser, PRIYA)
    token = browser.cookies["session"]
    await browser.post("/api/sign-out")
    assert not browser.cookies
    browser.cookies.set("session", token)  # a copy of the old cookie doesn't work either
    assert (await browser.get("/chat")).status_code == 401


async def test_hr_generates_a_code_and_the_employee_sets_a_password_with_it(browser):
    await sign_in(browser, ANNA)
    response = await browser.post("/api/invites", json={"employee_id": " HR-EMP-00001 "})
    assert response.status_code == 200
    code = response.json()["code"]
    await browser.post("/api/sign-out")

    assert "<h1>Set your password</h1>" in (await browser.get("/set-password")).text
    short = await browser.post("/api/set-password", json={"code": code, "password": "short"})
    assert short.status_code == 400 and "at least 12" in short.json()["detail"]
    new = {"code": f" {code} ", "password": "a different password"}
    assert (await browser.post("/api/set-password", json=new)).status_code == 204
    assert (await sign_in(browser, PRIYA, "a different password")).status_code == 204
    again = await browser.post("/api/set-password", json=new)
    assert again.status_code == 400 and "already used" in again.json()["detail"]


async def test_a_code_for_an_unknown_employee_is_explained(browser):
    await sign_in(browser, ANNA)
    response = await browser.post("/api/invites", json={"employee_id": "HR-EMP-99999"})
    assert response.status_code == 400 and "no employee HR-EMP-99999" in response.json()["detail"]


async def test_only_hr_can_generate_codes(browser):
    invite = {"employee_id": "HR-EMP-00001"}
    assert (await browser.post("/api/invites", json=invite)).status_code == 401
    await sign_in(browser, PRIYA)
    assert (await browser.post("/api/invites", json=invite)).status_code == 403
