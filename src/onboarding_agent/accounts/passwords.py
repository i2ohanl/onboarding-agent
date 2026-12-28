"""Hashing and checking passwords, using Python's built-in scrypt.

We store a scrambled form that can't be turned back into the password. The
random salt makes two people with the same password get different results.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os

MIN_CHARS = 12


class PasswordRejected(ValueError):
    """The chosen password isn't acceptable. The message is for the person choosing it."""


async def hash_password(password: str) -> str:
    if len(password) < MIN_CHARS:
        raise PasswordRejected(f"Please use at least {MIN_CHARS} characters. A few unrelated words work well.")
    salt = os.urandom(16)
    return f"{salt.hex()}${(await _scrypt(password, salt)).hex()}"


async def verify_password(password: str, stored: str) -> bool:
    salt, expected = (bytes.fromhex(part) for part in stored.split("$"))
    return hmac.compare_digest(await _scrypt(password, salt), expected)


async def _scrypt(password: str, salt: bytes) -> bytes:
    # Takes about 0.1 s, so it runs in a thread: other people's chats keep streaming meanwhile.
    return await asyncio.to_thread(hashlib.scrypt, password.encode(), salt=salt, n=2**14, r=8, p=5, dklen=32)
