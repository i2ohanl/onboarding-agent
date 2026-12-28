import pytest

from onboarding_agent.accounts.passwords import PasswordRejected, hash_password, verify_password

GOOD = "correct horse battery"


async def test_right_password_matches_and_wrong_one_does_not():
    stored = await hash_password(GOOD)
    assert await verify_password(GOOD, stored)
    assert not await verify_password(GOOD + " ", stored)
    assert not await verify_password("", stored)


async def test_the_hash_hides_the_password_and_is_different_every_time():
    first, second = await hash_password(GOOD), await hash_password(GOOD)
    assert first != second
    assert GOOD not in first


async def test_short_passwords_are_refused():
    with pytest.raises(PasswordRejected, match="at least 12"):
        await hash_password("abcdefghijk")
    await hash_password("abcdefghijkl")
