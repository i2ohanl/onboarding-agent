"""Builds concrete adapters from CompanyConfig.

This is the ONLY place that knows which adapter classes exist. Supporting a
new external system = write an adapter + add one line to a table here.

Each entry also names the adapter's settings model and credential keys, so
``validate_connectors`` can check config without secrets (``check_config``)
and a bad setting fails at upload time, not at startup.

``build_adapters`` checks everything and reads every secret *before* building
anything, so a config or credential problem never leaves half the adapters
built with open connections.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from onboarding_agent.adapters.interfaces import (
    CalendarProvider,
    EmailProvider,
    EmbeddingProvider,
    HRProvider,
    LLMProvider,
    TicketingProvider,
)
from onboarding_agent.adapters.not_connected import (
    NotConnectedCalendar,
    NotConnectedEmail,
    NotConnectedHR,
    NotConnectedTicketing,
)
from onboarding_agent.adapters.providers.anthropic_llm import AnthropicLLMProvider
from onboarding_agent.adapters.providers.ollama_embeddings import OllamaEmbeddingProvider
from onboarding_agent.adapters.providers.file_ticketing import FileTicketingProvider, FileTicketingSettings
from onboarding_agent.adapters.providers.frappe_hr import FrappeHRProvider, FrappeSettings
from onboarding_agent.adapters.providers.mongo_hr import MongoHRProvider, MongoHRSettings
from onboarding_agent.adapters.providers.yaml_hr import YamlHRProvider, YamlHRSettings
from onboarding_agent.adapters.wrappers.coercing_hr import CoercingHRProvider
from onboarding_agent.config_loader import ConfigError, format_validation_error, resolve_credentials
from onboarding_agent.models.company.company import CompanyConfig, ConnectorConfig, EmbeddingConfig, LLMConfig


@dataclass(frozen=True)
class AdapterSpec:
    settings_model: type[BaseModel] | None  # None = settings are already validated (the LLM's are LLMConfig)
    build: Callable[[Any, dict[str, str]], Any]  # (validated settings, credentials) -> adapter
    credentials: tuple[str, ...] = ()  # keys the adapter needs in credentials_env


HR_ADAPTERS: dict[str, AdapterSpec] = {
    "frappe": AdapterSpec(FrappeSettings, FrappeHRProvider.from_config, ("api_key", "api_secret")),
    "mongodb": AdapterSpec(MongoHRSettings, MongoHRProvider.from_config),  # our own records; address from MONGODB_URI
    "yaml": AdapterSpec(YamlHRSettings, YamlHRProvider.from_config),  # demo / local development
}
TICKETING_ADAPTERS: dict[str, AdapterSpec] = {
    "file": AdapterSpec(FileTicketingSettings, FileTicketingProvider.from_config),  # demo; "jira" in component 11
}
EMAIL_ADAPTERS: dict[str, AdapterSpec] = {}  # out of scope for v1
CALENDAR_ADAPTERS: dict[str, AdapterSpec] = {}  # out of scope for v1
LLM_ADAPTERS: dict[str, AdapterSpec] = {
    "anthropic": AdapterSpec(None, AnthropicLLMProvider.from_config, ("api_key",)),
}
# Embedding builders get (EmbeddingConfig, environment) instead of credentials: they
# need no secret, only the service's address, which differs per deployment.
EMBEDDING_ADAPTERS: dict[str, AdapterSpec] = {
    "ollama": AdapterSpec(None, OllamaEmbeddingProvider.from_config),
}


@dataclass
class Adapters:
    hr: HRProvider
    ticketing: TicketingProvider
    email: EmailProvider
    calendar: CalendarProvider
    llm: LLMProvider
    embeddings: EmbeddingProvider

    async def aclose(self) -> None:
        """Close every adapter even if one fails, so one broken connection can't leak the rest."""
        errors: list[Exception] = []
        for adapter in (self.hr, self.ticketing, self.email, self.calendar, self.llm, self.embeddings):
            try:
                await adapter.aclose()
            except Exception as exc:  # noqa: BLE001 - collected and re-raised below
                errors.append(exc)
        if errors:
            raise errors[0]


_TABLES: dict[str, dict[str, AdapterSpec]] = {
    "hr": HR_ADAPTERS,
    "ticketing": TICKETING_ADAPTERS,
    "email": EMAIL_ADAPTERS,
    "calendar": CALENDAR_ADAPTERS,
}


def _missing_credentials(where: str, spec: AdapterSpec, name: str, credentials_env: dict[str, str]) -> None:
    missing = [k for k in spec.credentials if k not in credentials_env]
    if missing:
        raise ConfigError(f"{where}.credentials_env: missing key(s) {missing} for '{name}'")


def _check(kind: str, cfg: ConnectorConfig) -> tuple[AdapterSpec, BaseModel] | None:
    """Validate one connector's config without touching credentials values."""
    if not cfg.enabled:
        return None
    table = _TABLES[kind]
    spec = table.get(cfg.adapter or "")
    if spec is None:
        raise ConfigError(f"connectors.{kind}: unknown adapter '{cfg.adapter}' (known: {sorted(table) or 'none yet'})")
    _missing_credentials(f"connectors.{kind}", spec, cfg.adapter or "", cfg.credentials_env)
    assert spec.settings_model is not None  # every connector adapter declares its settings
    try:
        settings = spec.settings_model.model_validate(cfg.settings)
    except ValidationError as exc:
        raise ConfigError(f"connectors.{kind}.settings is invalid:\n{format_validation_error(exc)}") from exc
    return spec, settings


def _check_llm(cfg: LLMConfig) -> AdapterSpec:
    spec = LLM_ADAPTERS.get(cfg.provider)
    if spec is None:
        raise ConfigError(f"llm.provider: unknown provider '{cfg.provider}' (known: {sorted(LLM_ADAPTERS)})")
    _missing_credentials("llm", spec, cfg.provider, cfg.credentials_env)
    return spec


def _check_embeddings(cfg: EmbeddingConfig) -> AdapterSpec:
    spec = EMBEDDING_ADAPTERS.get(cfg.provider)
    if spec is None:
        raise ConfigError(
            f"embeddings.provider: unknown provider '{cfg.provider}' (known: {sorted(EMBEDDING_ADAPTERS)})"
        )
    return spec


def validate_connectors(config: CompanyConfig) -> list[str]:
    """Check the LLM, the embedding provider and every enabled connector: adapter, settings, credential names. Needs no secrets.

    Returns every problem (empty = valid), one per connector, so ``check_config``
    shows them all in one run, like ``cross_check``.
    """
    problems: list[str] = []
    checks: list[Callable[[], Any]] = [lambda: _check_llm(config.llm), lambda: _check_embeddings(config.embeddings)]
    checks += [lambda kind=kind: _check(kind, getattr(config.connectors, kind)) for kind in _TABLES]
    for check in checks:
        try:
            check()
        except ConfigError as exc:
            problems.append(str(exc))
    return problems


def build_embeddings(config: CompanyConfig, env: Mapping[str, str] | None = None) -> EmbeddingProvider:
    try:
        spec = _check_embeddings(config.embeddings)
    except ConfigError as exc:
        raise ConfigError(f"embedding config is invalid:\n  - {exc}") from exc
    return spec.build(config.embeddings, os.environ if env is None else env)


def _build_one(kind: str, config: CompanyConfig, env: Mapping[str, str] | None, stub: Callable[[], Any]) -> Any:
    cfg: ConnectorConfig = getattr(config.connectors, kind)
    try:
        checked = _check(kind, cfg)
    except ConfigError as exc:
        raise ConfigError(f"connector config is invalid:\n  - {exc}") from exc
    if checked is None:
        return stub()
    spec, settings = checked
    return spec.build(settings, resolve_credentials(cfg, env))


def build_hr(config: CompanyConfig, env: Mapping[str, str] | None = None) -> HRProvider:
    """Just the HR adapter, for tools (like the onboarding CLI) that need no LLM or API keys."""
    hr = _build_one("hr", config, env, NotConnectedHR)
    # Same wrapper as build_adapters: custom-field conversion for every real HR adapter.
    return CoercingHRProvider(hr, config.custom_fields) if config.connectors.hr.enabled else hr


def build_ticketing(config: CompanyConfig, env: Mapping[str, str] | None = None) -> TicketingProvider:
    """Just the ticketing adapter (the not-connected stand-in when it's switched off)."""
    return _build_one("ticketing", config, env, NotConnectedTicketing)


def build_adapters(config: CompanyConfig, env: Mapping[str, str] | None = None) -> Adapters:
    problems = validate_connectors(config)
    if problems:
        raise ConfigError("connector config is invalid:\n" + "\n".join(f"  - {p}" for p in problems))

    # Read every secret before building anything (see module docstring).
    c = config.connectors
    llm_spec = _check_llm(config.llm)
    llm_credentials = resolve_credentials(config.llm, env)
    planned: dict[str, tuple[AdapterSpec, BaseModel, dict[str, str]] | None] = {}
    for kind in _TABLES:
        cfg: ConnectorConfig = getattr(c, kind)
        checked = _check(kind, cfg)
        planned[kind] = None if checked is None else (*checked, resolve_credentials(cfg, env))

    def build(kind: str, stub: Callable[[], Any]) -> Any:
        plan = planned[kind]
        return stub() if plan is None else plan[0].build(plan[1], plan[2])

    hr = build("hr", NotConnectedHR)
    if c.hr.enabled:
        # Every real HR adapter gets custom-field type conversion, whichever system it talks to.
        hr = CoercingHRProvider(hr, config.custom_fields)
    return Adapters(
        hr=hr,
        ticketing=build("ticketing", NotConnectedTicketing),
        email=build("email", NotConnectedEmail),
        calendar=build("calendar", NotConnectedCalendar),
        llm=llm_spec.build(config.llm, llm_credentials),
        embeddings=build_embeddings(config, env),
    )
