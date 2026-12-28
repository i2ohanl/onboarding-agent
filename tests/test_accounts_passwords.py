import asyncio
import threading
import time

import pytest

from onboarding_agent.accounts import passwords
from onboarding_agent.accounts.passwords import MAX_CHARS, PasswordHasher, PasswordRejected

GOOD = "correct horse battery"


async def test_right_password_matches_and_wrong_one_does_not():
    hasher = PasswordHasher()
    stored = await hasher.hash(GOOD)
    assert await hasher.verify(GOOD, stored)
    assert not await hasher.verify(GOOD + " ", stored)
    assert not await hasher.verify("", stored)


async def test_the_hash_hides_the_password_and_is_different_every_time():
    hasher = PasswordHasher()
    first, second = await hasher.hash(GOOD), await hasher.hash(GOOD)
    assert first != second
    assert GOOD not in first
    assert first.startswith("scrypt$16384$8$5$")  # the cost travels with the hash


async def test_accented_letters_match_however_the_keyboard_sends_them():
    hasher = PasswordHasher()
    assert await hasher.verify("cafe\u0301 au lait please", await hasher.hash("caf\u00e9 au lait please"))


@pytest.mark.parametrize("bad, reason", [
    ("short", "at least 12"),
    ("a" * 20, "too easy"),
    ("ab c" * 40, "at most 128"),
    ("correct horse \ud800 battery", "can't use"),
])
async def test_unacceptable_new_passwords_say_why(bad, reason):
    with pytest.raises(PasswordRejected, match=reason):
        await PasswordHasher().hash(bad)


async def test_length_limits_are_inclusive():
    hasher = PasswordHasher()
    await hasher.hash("abcdefghijkl")
    await hasher.hash(("abcd" * MAX_CHARS)[:MAX_CHARS])


async def test_impossible_passwords_just_do_not_match():
    hasher = PasswordHasher()
    stored = await hasher.hash(GOOD)
    assert not await hasher.verify("x" * 1_000_000, stored)
    assert not await hasher.verify("\ud800", stored)


async def test_no_account_does_the_same_work_and_never_matches(monkeypatch):
    calls = []
    real = passwords._scrypt
    monkeypatch.setattr(passwords, "_scrypt", lambda *a: calls.append(a[2:]) or real(*a))
    hasher = PasswordHasher()
    stored = await hasher.hash(GOOD)
    calls.clear()
    assert not await hasher.verify("wrong password", stored)
    assert not await hasher.verify("wrong password", None)
    assert len(calls) == 2 and calls[0] == calls[1]


async def test_no_account_never_matches_even_if_the_placeholder_does(monkeypatch):
    monkeypatch.setattr(passwords, "_scrypt", lambda *a: bytes(32))
    assert not await PasswordHasher().verify(GOOD, None)


@pytest.mark.parametrize("damaged", ["", "plain text", "md5$1$1$1$AAAA$AAAA", "scrypt$x$8$5$AAAA$AAAA",
                                     "scrypt$16384$8$5$!!$!!", "scrypt$16384$8$5$$"])
async def test_a_damaged_hash_is_an_error_not_a_wrong_password(damaged):
    with pytest.raises(ValueError, match="damaged"):
        await PasswordHasher().verify(GOOD, damaged)


async def test_only_a_few_hashes_run_at_once(monkeypatch):
    lock, running, most = threading.Lock(), 0, 0

    def slow(*args):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.02)
        with lock:
            running -= 1
        return bytes(32)

    monkeypatch.setattr(passwords, "_scrypt", slow)
    hasher = PasswordHasher(max_concurrent=2)
    await asyncio.gather(*(hasher.verify(GOOD, None) for _ in range(8)))
    assert most == 2
