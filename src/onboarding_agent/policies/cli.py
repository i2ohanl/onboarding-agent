"""Load and try out policies from the command line, until the admin console exists.

    uv run python -m onboarding_agent.policies.cli ingest seed/policies/policies.yaml
    uv run python -m onboarding_agent.policies.cli search "How much holiday do I get?" --attr location=London
    uv run python -m onboarding_agent.policies.cli list
    uv run python -m onboarding_agent.policies.cli delete expenses

Needs MongoDB (``docker compose up -d``) and Ollama; no API keys.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path

from pydantic import Field

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.registry import build_embeddings
from onboarding_agent.config_loader import ConfigError, load_yaml_model
from onboarding_agent.models.core.common import StrictModel
from onboarding_agent.models.company.company import CompanyConfig
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.models.policies.policy import PolicyUpload
from onboarding_agent.policies.audience import filterable_attributes
from onboarding_agent.policies.ingest import IngestionError, ingest_policy, validate_upload
from onboarding_agent.policies.search import search_policies
from onboarding_agent.policies.store import MongoPolicyStore, StoreError
from onboarding_agent.storage.mongo import connect


class ManifestEntry(PolicyUpload):
    file: str = Field(min_length=1, description="Path relative to the manifest")


class Manifest(StrictModel):
    policies: list[ManifestEntry] = Field(min_length=1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="policies", description="Ingest and search HR policies.")
    parser.add_argument("--config", default="config", help="folder with company.yaml (default: config)")
    sub = parser.add_subparsers(dest="command", required=True)
    p_ingest = sub.add_parser("ingest", help="ingest every policy listed in a manifest YAML")
    p_ingest.add_argument("manifest")
    p_search = sub.add_parser("search", help="search as an employee with the given attributes")
    p_search.add_argument("question")
    p_search.add_argument("--attr", action="append", default=[], metavar="NAME=VALUE",
                          help="employee attribute, e.g. location=London (repeatable)")
    p_search.add_argument("--limit", type=int, default=5)
    sub.add_parser("list", help="list stored policies")
    p_delete = sub.add_parser("delete", help="delete a policy and its passages")
    p_delete.add_argument("policy_id")
    args = parser.parse_args(argv)

    try:
        company = load_yaml_model(Path(args.config) / "company.yaml", CompanyConfig)
        return asyncio.run(_run(args, company))
    except (ConfigError, StoreError, AdapterError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


async def _run(args: argparse.Namespace, company: CompanyConfig) -> int:
    client, db = connect()
    store = MongoPolicyStore(client, db)
    embedder = build_embeddings(company)
    attributes = filterable_attributes(company.custom_fields)
    try:
        if args.command == "list":
            for p in await store.list_policies():
                print(f"{p.policy_id:24} {p.chunk_count:3} passages  {p.citation_label}  applies to: {p.applies_to.root or 'everyone'}")
            return 0
        if args.command == "delete":
            found = await store.delete_policy(args.policy_id)
            print(f"✓ deleted {args.policy_id}" if found else f"✗ no policy '{args.policy_id}'")
            return 0 if found else 1

        await store.ensure_ready(company.embeddings.dimensions, attributes)
        if args.command == "ingest":
            return await _ingest(Path(args.manifest), company, embedder, store)
        return await _search(args, company, embedder, store, attributes)
    finally:
        await embedder.aclose()
        await client.close()


async def _ingest(path: Path, company: CompanyConfig, embedder, store) -> int:  # noqa: ANN001
    manifest = load_yaml_model(path, Manifest)
    # Check every entry before indexing any, so a typo in the last one doesn't leave a half-loaded set.
    problems: list[str] = []
    for entry in manifest.policies:
        try:
            validate_upload(PolicyUpload.model_validate(entry.model_dump(exclude={"file"})), company)
        except IngestionError as exc:
            problems.append(str(exc))
        if not (path.parent / entry.file).is_file():
            problems.append(f"policy '{entry.policy_id}': file not found: {entry.file}")
    if problems:
        print("✗ manifest has problems, nothing was ingested:\n" + "\n".join(f"  - {p}" for p in problems), file=sys.stderr)
        return 1

    failed = 0
    for entry in manifest.policies:
        file = path.parent / entry.file
        try:
            result = await ingest_policy(
                PolicyUpload.model_validate(entry.model_dump(exclude={"file"})), file.name, file.read_bytes(),
                company=company, embedder=embedder, store=store,
            )
            print(f"✓ {result.policy_id:24} {result.chunk_count} passages")
        except IngestionError as exc:
            failed += 1
            print(f"✗ {entry.policy_id}: {exc}", file=sys.stderr)
    return 1 if failed else 0


async def _search(args: argparse.Namespace, company: CompanyConfig, embedder, store, attributes: list[str]) -> int:  # noqa: ANN001
    attrs: dict[str, str] = {}
    for item in args.attr:
        name, sep, value = item.partition("=")
        if not sep or name not in attributes:
            print(f"✗ --attr {item!r}: use NAME=VALUE with NAME one of {attributes}", file=sys.stderr)
            return 1
        attrs[name] = value
    # Standard attributes are required on Employee; "unspecified" matches no restriction,
    # so leaving one out behaves like an employee with no value for it.
    employee = Employee(
        id="cli", name="Command line", start_date=date.today(),
        role=attrs.pop("role", "unspecified"), location=attrs.pop("location", "unspecified"),
        employment_type=attrs.pop("employment_type", "unspecified"), custom_fields=attrs,
    )
    hits = await search_policies(args.question, employee, embedder=embedder, store=store,
                                 attributes=attributes, limit=args.limit)
    if not hits:
        print("(no passages apply to this employee)")
    for h in hits:
        snippet = " ".join(h.text.split())[:160]
        print(f"{h.score:.3f}  {h.citation_label}\n       {snippet}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
