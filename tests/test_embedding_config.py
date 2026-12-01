import pytest
from pydantic import ValidationError

from onboarding_agent.adapters.registry import build_adapters, build_embeddings, validate_connectors
from onboarding_agent.config_loader import ConfigError
from onboarding_agent.models import CompanyConfig, EmbeddingConfig

BASE = {
    "company_name": "X", "escalation": {"name": "P", "email": "p@x.example"},
    "avatars": {"a": "/static/a.png"}, "persona": {"name": "W", "avatar": "a", "tone": "warm"},
}


def test_defaults_match_the_decided_setup():
    cfg = CompanyConfig.model_validate(BASE).embeddings
    assert (cfg.provider, cfg.model, cfg.dimensions) == ("ollama", "qwen3-embedding:4b", 1024)


@pytest.mark.parametrize(
    "bad",
    [{"modle": "x"}, {"dimensions": 10}, {"dimensions": 100_000}, {"model": ""}, {"max_chunk_chars": 50}],
)
def test_typos_and_bad_values_fail_loudly(bad):
    with pytest.raises(ValidationError):
        EmbeddingConfig.model_validate(bad)


def test_prefixes_keep_their_whitespace():
    assert EmbeddingConfig(query_prefix="Query: ").query_prefix == "Query: "


async def test_unknown_provider_is_reported_and_blocks_building():
    cfg = CompanyConfig.model_validate({**BASE, "embeddings": {"provider": "voyage"}})
    assert any("embeddings.provider: unknown provider 'voyage'" in p for p in validate_connectors(cfg))
    with pytest.raises(ConfigError, match="voyage"):
        build_embeddings(cfg, {})
    with pytest.raises(ConfigError, match="voyage"):
        build_adapters(cfg, {"ANTHROPIC_API_KEY": "a"})


async def test_build_adapters_includes_embeddings():
    adapters = build_adapters(CompanyConfig.model_validate(BASE), {"ANTHROPIC_API_KEY": "a", "OLLAMA_URL": "http://o:1"})
    assert type(adapters.embeddings).__name__ == "OllamaEmbeddingProvider"
    assert adapters.embeddings._base_url == "http://o:1"
    await adapters.aclose()
