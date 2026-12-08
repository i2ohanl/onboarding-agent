"""Validate the company config, blueprint and service desk catalogue: ``uv run python -m onboarding_agent.check_config``.

Checks every file independently and reports all problems in one run, so fixing
one file doesn't reveal a fresh batch of errors in the other. Checks that need
company.yaml (connectors, cross-file conditions) are skipped if it doesn't load.
Needs no secrets: credentials are checked by name only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from onboarding_agent.adapters.registry import validate_connectors
from onboarding_agent.config_loader import (
    SERVICE_DESK_FILE,
    ConfigError,
    check_service_desk,
    cross_check,
    load_yaml_model,
)
from onboarding_agent.models import Blueprint, CompanyConfig
from onboarding_agent.models.service_desk.catalog import ServiceDeskCatalog


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_config", description="Validate company.yaml, blueprint.yaml and service_desk.yaml without needing any secrets."
    )
    parser.add_argument("config_dir", nargs="?", default="config", help="folder with the YAML files (default: config)")
    root = Path(parser.parse_args(argv).config_dir)

    ok: list[str] = []
    errors: list[str] = []

    company = blueprint = None
    try:
        company = load_yaml_model(root / "company.yaml", CompanyConfig)
        ok.append(f"company.yaml   — {company.company_name}, persona '{company.persona.name}'")
    except ConfigError as exc:
        errors.append(str(exc))
    try:
        blueprint = load_yaml_model(root / "blueprint.yaml", Blueprint)
        ok.append(f"blueprint.yaml — '{blueprint.name}', {len(blueprint.tasks)} tasks")
    except ConfigError as exc:
        errors.append(str(exc))

    catalog = None
    desk_path = root / SERVICE_DESK_FILE
    if desk_path.exists():
        try:
            catalog = load_yaml_model(desk_path, ServiceDeskCatalog)
            ok.append(f"{SERVICE_DESK_FILE} — {len(catalog.request_types)} request types for the {catalog.desk_name}")
        except ConfigError as exc:
            errors.append(str(exc))
    else:
        ok.append(f"{SERVICE_DESK_FILE} — none, so the agent won't raise service desk requests")

    if company is not None:
        if catalog is not None:
            problems = check_service_desk(company, catalog)
            if problems:
                errors.append(f"{SERVICE_DESK_FILE} doesn't match company.yaml:\n" + "\n".join(f"  - {p}" for p in problems))
            elif not company.connectors.ticketing.enabled:
                ok.append(f"{SERVICE_DESK_FILE} — the ticketing connector is off, so the agent won't offer these yet")
        problems = validate_connectors(company)
        if problems:
            errors.append("connectors are invalid:\n" + "\n".join(f"  - {p}" for p in problems))
        else:
            enabled = [k for k, c in company.connectors if c.enabled]
            ok.append(
                f"connectors     — llm '{company.llm.provider}', embeddings '{company.embeddings.provider}' "
                f"({company.embeddings.model}), {', '.join(enabled) or 'none'} enabled, settings valid"
            )
        if blueprint is not None:
            problems = cross_check(company, blueprint)
            if problems:
                errors.append("config files are inconsistent:\n" + "\n".join(f"  - {p}" for p in problems))

    for line in ok:
        print(f"✓ {line}")
    for err in errors:
        print(f"✗ {err}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
