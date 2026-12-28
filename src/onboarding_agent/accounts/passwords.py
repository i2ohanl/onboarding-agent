"""Password rules and hashing, using Python's built-in scrypt.

scrypt is slow and memory-hungry on purpose, so a stolen database can't be
guessed through quickly. The cost is one of OWASP's equivalent recommended
settings, picked for its low memory (about 16 MB per hash) because the app is
meant to run on a 1 GiB server. For the same reason only a few hashes run at
once; further sign-ins wait their turn.

Each hash records the cost it was made with, so raising the cost later doesn't
lock anyone out.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import os
import unicodedata

MIN_CHARS = 12
MAX_CHARS = 128  # far beyond any real password; stops huge inputs being hashed

_N, _R, _P = 2**14, 8, 5
_SALT_BYTES = 16
_KEY_BYTES = 32
_MAX_MEMORY = 64 * 1024 * 1024
_SCHEME = "scrypt"


class PasswordRejected(ValueError):
    """The chosen password isn't acceptable. The message is for the person choosing it."""


class PasswordHasher:
    def __init__(self, *, max_concurrent: int = 2) -> None:
        self._slots = asyncio.Semaphore(max_concurrent)

    async def hash(self, password: str) -> str:
        """Hash a newly chosen password. Raises PasswordRejected if it breaks the rules."""
        data = _check_new(password)
        salt = os.urandom(_SALT_BYTES)
        async with self._slots:
            key = await asyncio.to_thread(_scrypt, data, salt, _N, _R, _P, _KEY_BYTES)
        return "$".join([_SCHEME, str(_N), str(_R), str(_P), _encode(salt), _encode(key)])

    async def verify(self, password: str, stored: str | None) -> bool:
        """Whether the password matches.

        ``stored=None`` (no such account, or no password set yet) does the same
        work and returns False. Skipping it would make unknown emails answer
        faster, which tells an outsider who has an account.

        Raises ValueError if ``stored`` isn't one of our hashes: that's damaged
        data, and calling it a wrong password would hide it.
        """
        n, r, p, salt, expected = _parse(stored if stored is not None else _NO_ACCOUNT)
        try:
            data = _prepare(password)
        except PasswordRejected:
            return False  # can't match: such a password could never have been set
        async with self._slots:
            key = await asyncio.to_thread(_scrypt, data, salt, n, r, p, len(expected))
        return hmac.compare_digest(key, expected) and stored is not None


def _check_new(password: str) -> bytes:
    data = _prepare(password)
    if len(_normalise(password)) < MIN_CHARS:
        raise PasswordRejected(f"Please use at least {MIN_CHARS} characters. A few unrelated words work well.")
    if len(set(password)) < 4:  # e.g. "aaaaaaaaaaaa"
        raise PasswordRejected("That password is too easy to guess. A few unrelated words work well.")
    return data


def _prepare(password: str) -> bytes:
    if len(password) > MAX_CHARS:
        raise PasswordRejected(f"Please use at most {MAX_CHARS} characters.")
    try:
        return _normalise(password).encode("utf-8")
    except UnicodeEncodeError:  # half of a character pair, which JSON can carry but no keyboard types
        raise PasswordRejected("That password has a character I can't use. Please try another.") from None


def _normalise(password: str) -> str:
    # Keyboards differ in how they send characters like "é"; this makes them all the same.
    return unicodedata.normalize("NFKC", password)


def _scrypt(data: bytes, salt: bytes, n: int, r: int, p: int, length: int) -> bytes:
    return hashlib.scrypt(data, salt=salt, n=n, r=r, p=p, maxmem=_MAX_MEMORY, dklen=length)


def _parse(stored: str) -> tuple[int, int, int, bytes, bytes]:
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        parsed = int(n), int(r), int(p), _decode(salt), _decode(key)
    except (ValueError, binascii.Error):
        raise ValueError("stored password hash is damaged") from None  # never include the hash itself
    if scheme != _SCHEME or len(parsed[3]) < _SALT_BYTES or len(parsed[4]) < _KEY_BYTES:
        raise ValueError("stored password hash is damaged")
    return parsed


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode(text: str) -> bytes:
    return base64.b64decode(text, validate=True)


# Checked when there's no real hash, so the work is the same. Nothing matches it.
_NO_ACCOUNT = "$".join([_SCHEME, str(_N), str(_R), str(_P), _encode(bytes(_SALT_BYTES)), _encode(bytes(_KEY_BYTES))])
