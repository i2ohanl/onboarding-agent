"""Persona: avatar catalog, override limits and the effective persona."""

import pytest
from pydantic import ValidationError

from onboarding_agent.models import (
    CompanyConfig, Persona, PersonaLimits, PersonaOverrides, resolve_persona, validate_overrides,
)

AVATARS = {"wren": "/static/avatars/wren.png", "robin": "/static/avatars/robin.png"}
BASELINE = Persona(name="Wren", avatar="wren", tone="warm", personality="Friendly colleague.")
LIMITS = PersonaLimits(allowed_tones=["warm", "concise"], max_personality_notes_chars=20)


def test_no_overrides_gives_the_baseline():
    p = resolve_persona(BASELINE, LIMITS, AVATARS, None)
    assert (p.name, p.avatar, p.avatar_url, p.tone, p.personality_notes) == (
        "Wren", "wren", "/static/avatars/wren.png", "warm", ""
    )


def test_allowed_overrides_apply():
    o = PersonaOverrides(user_id="u1", name="Robin", avatar="robin", tone="Concise", personality_notes="Use bullets.")
    assert validate_overrides(o, BASELINE, LIMITS, AVATARS) == []
    p = resolve_persona(BASELINE, LIMITS, AVATARS, o)
    assert (p.name, p.avatar_url, p.tone, p.personality_notes) == (
        "Robin", "/static/avatars/robin.png", "Concise", "Use bullets."
    )


def test_validation_reports_every_problem():
    limits = PersonaLimits(allow_rename=False, allowed_tones=["warm"], max_personality_notes_chars=5)
    o = PersonaOverrides(user_id="u1", name="Robin", avatar="eagle", tone="playful", personality_notes="too long")
    problems = validate_overrides(o, BASELINE, limits, AVATARS)
    assert problems == [
        "renaming the agent isn't allowed",
        "unknown avatar 'eagle' (choose from: robin, wren)",
        "tone 'playful' isn't allowed (choose from: warm)",
        "personality notes must be at most 5 characters",
    ]


def test_avatar_change_and_notes_can_be_switched_off():
    limits = PersonaLimits(allow_avatar_change=False, max_personality_notes_chars=0)
    o = PersonaOverrides(user_id="u1", avatar="robin", personality_notes="hi")
    assert validate_overrides(o, BASELINE, limits, AVATARS) == [
        "changing the avatar isn't allowed", "personality notes are turned off",
    ]


def test_tightened_limits_fall_back_to_baseline():
    """Overrides saved earlier, then HR tightens the limits: the agent quietly reverts, it doesn't break."""
    saved = PersonaOverrides(user_id="u1", name="Robin", avatar="robin", tone="concise", personality_notes="x" * 20)
    strict = PersonaLimits(allow_rename=False, allow_avatar_change=False, max_personality_notes_chars=5)
    p = resolve_persona(BASELINE, strict, AVATARS, saved)
    assert (p.name, p.avatar, p.tone, p.personality_notes) == ("Wren", "wren", "warm", "xxxxx")


def test_avatar_removed_from_catalog_falls_back_to_baseline():
    """The user picked "robin", then HR dropped it from the catalog: show the baseline, not a broken image."""
    saved = PersonaOverrides(user_id="u1", avatar="robin")
    p = resolve_persona(BASELINE, LIMITS, {"wren": AVATARS["wren"]}, saved)
    assert (p.avatar, p.avatar_url) == ("wren", "/static/avatars/wren.png")


def test_overrides_are_strict():
    with pytest.raises(ValidationError, match="Extra inputs"):
        PersonaOverrides(user_id="u1", avatar_url="https://tracker.example/x.png")


def _company(**kw) -> dict:
    return {"company_name": "Acme", "escalation": {"name": "HR", "email": "hr@acme.example"},
            "avatars": AVATARS, "persona": {"name": "Wren", "avatar": "wren", "tone": "warm"}} | kw


@pytest.mark.parametrize("url", ["https://cdn.example/a.png", "//cdn.example/a.png", "static/a.png"])
def test_avatar_urls_must_be_local(url):
    with pytest.raises(ValidationError, match="must be local paths"):
        CompanyConfig.model_validate(_company(avatars={"wren": url}))


@pytest.mark.parametrize("avatar_id", ["Wren Bird", "../wren", ""])
def test_avatar_ids_must_be_simple_names(avatar_id):
    with pytest.raises(ValidationError, match="avatar ids must be simple names"):
        CompanyConfig.model_validate(_company(avatars={avatar_id: "/static/avatars/x.png"}))


def test_baseline_avatar_must_be_in_catalog():
    with pytest.raises(ValidationError, match="baseline persona avatar 'eagle'"):
        CompanyConfig.model_validate(_company(persona={"name": "Wren", "avatar": "eagle", "tone": "warm"}))
