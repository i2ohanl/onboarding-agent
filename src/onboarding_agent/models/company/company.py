"""Company-wide configuration (config/company.yaml)."""

from __future__ import annotations

import re
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ConfigDict, Field, field_validator, model_validator

from onboarding_agent.models.core.common import StrictModel
from onboarding_agent.models.core.attributes import CustomFieldDef
from onboarding_agent.models.persona.persona import Persona, PersonaLimits, check_avatar_catalog
from onboarding_agent.models.progression.progression import ProgressionConfig

ENV_VAR_NAME = r"^[A-Z][A-Z0-9_]*$"


def _check_env_names(v: dict[str, str]) -> dict[str, str]:
    bad = [k for k, name in v.items() if not re.fullmatch(ENV_VAR_NAME, name)]
    if bad:
        raise ValueError(
            f"credentials_env values must be environment variable NAMES (UPPER_SNAKE), "
            f"not secrets; check keys {bad}"
        )
    return v


class EscalationContact(StrictModel):
    """Who the agent hands questions to when no policy answers them.

    Escalation is sent by email after the employee confirms. When that can't
    happen (email not connected, or down), the agent tells the employee how to
    reach the contact themselves: ``manual_contact`` if HR wrote one, otherwise
    a sentence built from the name and email, so there's always a way forward.
    """

    name: str = Field(min_length=1)
    email: str = Field(min_length=3, pattern=r"^[^@\s]+@[^@\s]+$")
    note: str = Field(default="", description="Speakable hint, e.g. 'People Team, replies within a day'")
    manual_contact: str = Field(
        default="",
        max_length=500,
        description="Speakable instructions for reaching the contact without the agent, "
        "e.g. 'Email people@... or visit the People Team desk on the 2nd floor'",
    )

    @property
    def how_to_reach(self) -> str:
        return self.manual_contact or f"You can email the {self.name} directly at {self.email}."


class LLMConfig(StrictModel):
    provider: str = "anthropic"
    model: str = "claude-opus-5-5"
    max_tokens: int = Field(default=16000, ge=256)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    refusal_fallback: bool = Field(
        default=True, description="Retry safety-classifier declines on a fallback model (Anthropic only)"
    )
    credentials_env: dict[str, str] = {"api_key": "ANTHROPIC_API_KEY"}

    @field_validator("credentials_env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        return _check_env_names(v)


class EmbeddingConfig(StrictModel):
    # Prefixes are sent to the model byte for byte; StrictModel's whitespace stripping
    # would turn "Query: " into "Query:" and the model would see "Query:How much...".
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    provider: str = "ollama"
    model: str = Field(default="qwen3-embedding:4b", min_length=1)
    dimensions: int = Field(default=1024, ge=64, le=8192, description="Vector length requested from the model")
    query_prefix: str = Field(
        default="",
        description="Put in front of search queries; many models need it (qwen3: an 'Instruct: ...\\nQuery: ' line)",
    )
    document_prefix: str = Field(default="", description="Put in front of stored passages (nomic: 'search_document: ')")
    max_chunk_chars: int = Field(
        default=1800, ge=200, le=8000,
        description="Longest passage stored; keeps every chunk well inside the model's input limit",
    )


class ConnectorConfig(StrictModel):
    enabled: bool = False
    adapter: str | None = Field(default=None, description="Registered adapter name, e.g. 'frappe'")
    settings: dict[str, Any] = {}
    credentials_env: dict[str, str] = {}

    @field_validator("credentials_env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        return _check_env_names(v)

    @model_validator(mode="after")
    def _adapter_required(self) -> ConnectorConfig:
        if self.enabled and not self.adapter:
            raise ValueError("an enabled connector must name its adapter")
        return self


class Connectors(StrictModel):
    hr: ConnectorConfig = ConnectorConfig()
    ticketing: ConnectorConfig = ConnectorConfig()
    email: ConnectorConfig = ConnectorConfig()
    calendar: ConnectorConfig = ConnectorConfig()


class EmployeeOptions(StrictModel):
    """What HR picks from when adding a hire. An empty list means any text is accepted.

    Conditions match on the exact words, so a typo ("Londn") would quietly give
    someone the wrong onboarding tasks and policies.
    """

    location: list[str] = []
    employment_type: list[str] = []


class CompanyConfig(StrictModel):
    company_name: str
    timezone: str = "UTC"
    escalation: EscalationContact
    llm: LLMConfig = LLMConfig()
    embeddings: EmbeddingConfig = EmbeddingConfig()
    connectors: Connectors = Connectors()
    company_rules: list[str] = Field(default=[], description="Added to the system prompt after platform safety rules")
    avatars: dict[str, str] = Field(
        min_length=1, description="Avatar id -> local image path; the baseline and users pick from these"
    )
    persona: Persona
    persona_limits: PersonaLimits = PersonaLimits()
    employee_options: EmployeeOptions = EmployeeOptions()
    custom_fields: list[CustomFieldDef] = []
    progression: ProgressionConfig = ProgressionConfig()

    @field_validator("timezone")
    @classmethod
    def _check_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone '{v}'") from exc
        return v

    @field_validator("avatars")
    @classmethod
    def _check_avatars(cls, v: dict[str, str]) -> dict[str, str]:
        return check_avatar_catalog(v)

    @model_validator(mode="after")
    def _check_persona_within_limits(self) -> CompanyConfig:
        allowed = self.persona_limits.allowed_tones
        # Case-insensitive, matching validate_overrides in persona.py.
        if allowed and self.persona.tone.casefold() not in {t.casefold() for t in allowed}:
            raise ValueError(f"baseline persona tone '{self.persona.tone}' must be in allowed_tones {allowed}")
        if self.persona.avatar not in self.avatars:
            raise ValueError(
                f"baseline persona avatar '{self.persona.avatar}' must be one of avatars: {sorted(self.avatars)}"
            )
        return self
