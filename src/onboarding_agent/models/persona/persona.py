"""Agent persona: the company sets a baseline, each user may personalise within limits.

Persona only affects *style*. Prompt assembly puts it after the platform safety
rules and company rules, so it can never override them (principle 6).

Avatars are chosen by id from a company-provided catalog (``avatars`` in
company.yaml) rather than given as free URLs: a user-supplied URL would make
every page load call an outside server, leaking activity outside the company.
"""

from __future__ import annotations

import re
from typing import ClassVar

from pydantic import Field

from onboarding_agent.models.core.common import DataOwner, StrictModel

AVATAR_ID = r"^[a-z][a-z0-9_-]*$"


class VoiceSettings(StrictModel):
    """Reserved for a future voice client. Not used in v1."""

    provider: str | None = None
    voice_id: str | None = None


class AnimatedAvatarSettings(StrictModel):
    """Reserved for a future animated avatar. Not used in v1."""

    model_url: str | None = None


def check_avatar_catalog(avatars: dict[str, str]) -> dict[str, str]:
    """Avatar ids must be simple names and URLs must be local paths (served by this deployment)."""
    bad_ids = [i for i in avatars if not re.fullmatch(AVATAR_ID, i)]
    if bad_ids:
        raise ValueError(f"avatar ids must be simple names like 'wren': {bad_ids}")
    external = [i for i, url in avatars.items() if not url.startswith("/") or url.startswith("//")]
    if external:
        raise ValueError(f"avatar URLs must be local paths like '/static/avatars/x.png': {external}")
    return avatars


class Persona(StrictModel):
    """The company's baseline persona."""

    name: str = Field(min_length=1, max_length=40)
    avatar: str = Field(min_length=1, description="An id from the company's avatar catalog")
    tone: str = Field(min_length=1, max_length=40, description="e.g. warm, concise, playful")
    personality: str = Field(default="", max_length=600)
    voice: VoiceSettings | None = None
    animated_avatar: AnimatedAvatarSettings | None = None


class PersonaLimits(StrictModel):
    """What employees are allowed to change about their own agent."""

    allow_rename: bool = True
    allow_avatar_change: bool = True
    allowed_tones: list[str] = Field(default=[], description="Empty = only the baseline tone")
    max_personality_notes_chars: int = Field(default=280, ge=0, description="0 disables notes")


class PersonaOverrides(StrictModel):
    """A user's personalisation. User-owned: never shown to HR.

    Strict because it arrives from the user through the API: an unknown key is
    a client bug and should fail, not be silently dropped.
    """

    __data_owner__: ClassVar[DataOwner] = DataOwner.USER

    user_id: str
    name: str | None = Field(default=None, min_length=1, max_length=40)
    avatar: str | None = None
    tone: str | None = None
    personality_notes: str | None = None


class EffectivePersona(StrictModel):
    """The persona the agent actually uses for one user: baseline + allowed overrides.

    This is what prompt assembly and the client receive. ``avatar_url`` is
    resolved from the catalog so clients never deal with ids.
    """

    name: str
    avatar: str
    avatar_url: str
    tone: str
    personality: str
    personality_notes: str = ""
    voice: VoiceSettings | None = None
    animated_avatar: AnimatedAvatarSettings | None = None


def _tones(baseline: Persona, limits: PersonaLimits) -> set[str]:
    return {t.casefold() for t in limits.allowed_tones} | {baseline.tone.casefold()}


def validate_overrides(
    overrides: PersonaOverrides, baseline: Persona, limits: PersonaLimits, avatars: dict[str, str]
) -> list[str]:
    """Check a user's changes against the company's limits when they save them.

    Returns every problem at once (empty = valid) so the settings screen can
    show them all.
    """
    problems: list[str] = []
    if overrides.name is not None and overrides.name != baseline.name and not limits.allow_rename:
        problems.append("renaming the agent isn't allowed")
    if overrides.avatar is not None and overrides.avatar != baseline.avatar:
        if not limits.allow_avatar_change:
            problems.append("changing the avatar isn't allowed")
        elif overrides.avatar not in avatars:
            problems.append(f"unknown avatar '{overrides.avatar}' (choose from: {', '.join(sorted(avatars))})")
    if overrides.tone is not None and overrides.tone.casefold() not in _tones(baseline, limits):
        problems.append(f"tone '{overrides.tone}' isn't allowed (choose from: {', '.join(sorted(_tones(baseline, limits)))})")
    notes = overrides.personality_notes or ""
    if notes and limits.max_personality_notes_chars == 0:
        problems.append("personality notes are turned off")
    elif len(notes) > limits.max_personality_notes_chars:
        problems.append(f"personality notes must be at most {limits.max_personality_notes_chars} characters")
    return problems


def resolve_persona(
    baseline: Persona, limits: PersonaLimits, avatars: dict[str, str], overrides: PersonaOverrides | None
) -> EffectivePersona:
    """Combine the baseline with whatever the user's overrides are *currently* allowed to change.

    Re-checks rather than trusting saved overrides: HR may tighten the limits
    after a user saved them (e.g. remove a tone). Anything no longer allowed
    quietly falls back to the baseline instead of breaking the user's agent.
    """
    o = overrides or PersonaOverrides(user_id="")
    name = o.name if o.name and limits.allow_rename else baseline.name
    avatar = o.avatar if o.avatar in avatars and limits.allow_avatar_change else baseline.avatar
    tone = o.tone if o.tone and o.tone.casefold() in _tones(baseline, limits) else baseline.tone
    notes = (o.personality_notes or "")[: limits.max_personality_notes_chars]
    return EffectivePersona(
        name=name,
        avatar=avatar,
        avatar_url=avatars[avatar],
        tone=tone,
        personality=baseline.personality,
        personality_notes=notes,
        voice=baseline.voice,
        animated_avatar=baseline.animated_avatar,
    )
