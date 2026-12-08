"""Load HR-editable YAML into validated models and resolve credentials from the environment."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from onboarding_agent.models.onboarding.blueprint import Blueprint
from onboarding_agent.models.company.company import CompanyConfig, ConnectorConfig, LLMConfig
from onboarding_agent.models.core.attributes import validate_conditions
from onboarding_agent.models.service_desk.catalog import ServiceDeskCatalog

M = TypeVar("M", bound=BaseModel)

_BOOL_TAG = "tag:yaml.org,2002:bool"


class _Loader(yaml.SafeLoader):
    """SafeLoader where only true/false are booleans.

    PyYAML follows YAML 1.1, where yes/no/on/off are booleans too: ``[Yes, No]``
    loads as ``[True, False]`` and ``NO`` (Norway) as ``False``, which then fails
    validation with a baffling "should be a valid string". Words stay words here.
    """


_Loader.yaml_implicit_resolvers = {
    first_char: [(tag, regexp) for tag, regexp in resolvers if tag != _BOOL_TAG]
    for first_char, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(_BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))


class ConfigError(Exception):
    """A config file is missing, unparsable or invalid. The message is meant for HR admins."""


class MissingCredentialError(ConfigError):
    pass


def format_validation_error(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"]) or "(root)"
        lines.append(f"  - {where}: {err['msg']}")
    return "\n".join(lines)


def parse_model(data: object, model: type[M], source: str = "config") -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{source} is invalid:\n{format_validation_error(exc)}") from exc


def load_yaml_model(path: str | Path, model: type[M]) -> M:
    path = Path(path)
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 - _Loader is a SafeLoader
    except FileNotFoundError as exc:
        raise ConfigError(f"{path} not found") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if data is None:
        raise ConfigError(f"{path} is empty")
    return parse_model(data, model, source=str(path))


def cross_check(company: CompanyConfig, blueprint: Blueprint) -> list[str]:
    """Checks that need both files, e.g. task conditions against custom fields."""
    problems: list[str] = []
    for task in blueprint.tasks:
        where = f"blueprint task '{task.id}' conditions"
        problems += validate_conditions(task.conditions, company.custom_fields, where)
    return problems


def load_config(config_dir: str | Path) -> tuple[CompanyConfig, Blueprint]:
    """Load company.yaml and blueprint.yaml and check them against each other.

    Use this rather than loading the blueprint alone: on its own it can't tell
    whether a condition key like ``department`` is a real attribute.
    """
    root = Path(config_dir)
    company = load_yaml_model(root / "company.yaml", CompanyConfig)
    blueprint = load_yaml_model(root / "blueprint.yaml", Blueprint)
    problems = cross_check(company, blueprint)
    if problems:
        raise ConfigError("config files are inconsistent:\n" + "\n".join(f"  - {p}" for p in problems))
    return company, blueprint


SERVICE_DESK_FILE = "service_desk.yaml"


def load_service_desk(config_dir: str | Path, company: CompanyConfig) -> ServiceDeskCatalog | None:
    """Load service_desk.yaml, or None if the company has none (the agent then raises no requests).

    A separate file because the service desk team maintains it, not HR. Its
    conditions are checked against company.yaml's attributes, like the blueprint's.
    """
    path = Path(config_dir) / SERVICE_DESK_FILE
    if not path.exists():
        return None
    catalog = load_yaml_model(path, ServiceDeskCatalog)
    problems = check_service_desk(company, catalog)
    if problems:
        raise ConfigError(f"{path} doesn't match company.yaml:\n" + "\n".join(f"  - {p}" for p in problems))
    return catalog


def check_service_desk(company: CompanyConfig, catalog: ServiceDeskCatalog) -> list[str]:
    problems: list[str] = []
    for where, conditions in catalog.every_condition():
        problems += validate_conditions(conditions, company.custom_fields, where)
    return problems


def resolve_credentials(
    cfg: ConnectorConfig | LLMConfig, env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Turn {'api_key': 'FRAPPE_API_KEY'} into {'api_key': '<value from env>'}."""
    env = os.environ if env is None else env
    missing = [name for name in cfg.credentials_env.values() if not env.get(name)]
    if missing:
        raise MissingCredentialError(f"missing environment variable(s): {', '.join(missing)}")
    return {key: env[name] for key, name in cfg.credentials_env.items()}
