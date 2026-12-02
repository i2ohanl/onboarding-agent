from datetime import date
from pathlib import Path

import pytest
from policy_helpers import FakeEmbedder, FakeStore, make_pdf

from onboarding_agent.config_loader import load_yaml_model
from onboarding_agent.models import CompanyConfig
from onboarding_agent.policies.cli import Manifest
from onboarding_agent.policies.parsing import parse_policy_file
from onboarding_agent.policies.ingest import IngestionError, ingest_policy, validate_upload
from onboarding_agent.policies.store import StoreError

ROOT = Path(__file__).parent.parent
COMPANY = load_yaml_model(ROOT / "config" / "company.yaml", CompanyConfig)

LEAVE_MD = b"""# UK Annual Leave Policy

Covers London.

## Entitlement

25 days plus bank holidays.

## Carrying over

Up to 5 days.
"""
META = {"policy_id": "annual-leave-uk", "title": "UK Annual Leave Policy",
        "applies_to": {"location": ["London"]}, "effective_date": "2026-01-01"}


async def _ingest(meta=META, filename="leave.md", data=LEAVE_MD, embedder=None, store=None):
    embedder, store = embedder or FakeEmbedder(), store if store is not None else FakeStore()
    result = await ingest_policy(meta, filename, data, company=COMPANY, embedder=embedder, store=store)
    return result, embedder, store


async def test_ingest_stores_document_and_cited_chunks():
    result, embedder, store = await _ingest()
    assert result.chunk_count == 3
    document, chunks = store.saved["annual-leave-uk"]
    assert document.embedding_model == "fake-embed" and document.chunk_count == 3
    assert document.source_filename == "leave.md" and document.uploaded_at is not None
    assert "## Entitlement" in document.content
    assert [c.section for c in chunks] == [[], ["Entitlement"], ["Carrying over"]]  # title heading dropped
    assert [c.chunk_index for c in chunks] == [0, 1, 2]
    assert all(c.effective_date == date(2026, 1, 1) and c.embedding_model == "fake-embed" for c in chunks)
    assert chunks[1].audience == {"role": None, "location": ["london"], "employment_type": None, "tshirt_size": None,
                                  "dietary_requirements": None}
    # Embedded with title + section in front; stored text without it.
    assert embedder.documents[1] == "UK Annual Leave Policy > Entitlement\n\n25 days plus bank holidays."
    assert chunks[1].text == "25 days plus bank holidays."


async def test_pdf_chunks_cite_pages():
    _, _, store = await _ingest(filename="leave.pdf", data=make_pdf(["Page one.", "Page two."]))
    assert [(c.section, c.page) for c in store.saved["annual-leave-uk"][1]] == [([], 1), ([], 2)]


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        ({**META, "applies-to": {"location": ["London"]}}, "applies-to: Extra inputs are not permitted"),
        ({**META, "policy_id": "Annual Leave"}, "policy_id"),
        ({**META, "title": ""}, "title"),
        ({**META, "applies_to": {"departmnt": ["Sales"]}}, "unknown attribute 'departmnt'"),
        ({**META, "applies_to": {"tshirt_size": ["XXXL"]}}, r"\['xxxl'\] not in allowed values"),
    ],
)
async def test_bad_metadata_is_rejected_before_anything_is_embedded(meta, message):
    embedder, store = FakeEmbedder(), FakeStore()
    with pytest.raises(IngestionError, match=message):
        await _ingest(meta=meta, embedder=embedder, store=store)
    assert embedder.documents == [] and store.saved == {}


async def test_unreadable_file_is_an_ingestion_error():
    with pytest.raises(IngestionError, match="unsupported file type"):
        await _ingest(filename="leave.xlsx")


async def test_embedding_outage_stores_nothing():
    store = FakeStore()
    with pytest.raises(IngestionError, match="couldn't index 'leave.md' for search: .*is it running"):
        await _ingest(embedder=FakeEmbedder(fail=True), store=store)
    assert store.saved == {}


async def test_store_failure_is_reported():
    with pytest.raises(IngestionError, match="couldn't save"):
        await _ingest(store=FakeStore(fail=StoreError("couldn't save policy 'annual-leave-uk': timeout")))


async def test_too_many_chunks(monkeypatch):
    monkeypatch.setattr("onboarding_agent.policies.ingest.MAX_CHUNKS_PER_POLICY", 2)
    with pytest.raises(IngestionError, match="would make 3 passages"):
        await _ingest()


@pytest.mark.parametrize("folder", ["policies", "showcase"])
def test_demo_seed_manifests_are_valid_and_files_parse(folder):
    manifest_path = ROOT / "seed" / folder / "policies.yaml"
    manifest = load_yaml_model(manifest_path, Manifest)
    for entry in manifest.policies:
        validate_upload(entry.model_dump(exclude={"file"}), COMPANY)
        path = manifest_path.parent / entry.file
        assert path.is_file(), entry.file
        assert parse_policy_file(path.name, path.read_bytes()), entry.file
    ids = [e.policy_id for e in manifest.policies]
    assert len(ids) == len(set(ids))


def test_showcase_policy_is_not_loaded_by_the_demo_reset():
    # The showcase upload only works as a before/after if the reset (seed/policies) doesn't load it.
    seed = {e.policy_id for e in load_yaml_model(ROOT / "seed" / "policies" / "policies.yaml", Manifest).policies}
    showcase = {e.policy_id for e in load_yaml_model(ROOT / "seed" / "showcase" / "policies.yaml", Manifest).policies}
    assert not seed & showcase
