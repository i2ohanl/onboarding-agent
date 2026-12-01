import json

import httpx
import pytest
import respx

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.adapters.providers.ollama_embeddings import DEFAULT_URL, OllamaEmbeddingProvider
from onboarding_agent.models import EmbeddingConfig

BASE = "http://ollama.test"
CFG = EmbeddingConfig(model="qwen3-embedding:4b", dimensions=64, query_prefix="Query: ", document_prefix="Doc: ")


@pytest.fixture
async def ollama():
    provider = OllamaEmbeddingProvider(CFG, base_url=BASE, batch_size=2)
    yield provider
    await provider.aclose()


def _vectors(n: int, dims: int = 64) -> dict:
    return {"embeddings": [[0.1 * (i + 1)] * dims for i in range(n)]}


@respx.mock
async def test_documents_are_prefixed_batched_and_never_truncated(ollama):
    route = respx.post(f"{BASE}/api/embed").mock(
        side_effect=lambda req: httpx.Response(200, json=_vectors(len(json.loads(req.content)["input"])))
    )
    vectors = await ollama.embed_documents(["a", "b", "c"])
    assert len(vectors) == 3
    bodies = [json.loads(c.request.content) for c in route.calls]
    assert [b["input"] for b in bodies] == [["Doc: a", "Doc: b"], ["Doc: c"]]
    assert all(b["truncate"] is False and b["dimensions"] == 64 and b["model"] == "qwen3-embedding:4b" for b in bodies)


@respx.mock
async def test_query_gets_query_prefix(ollama):
    route = respx.post(f"{BASE}/api/embed").respond(json=_vectors(1))
    assert await ollama.embed_query("holiday?") == pytest.approx([0.1] * 64)
    assert json.loads(route.calls.last.request.content)["input"] == ["Query: holiday?"]


async def test_no_documents_means_no_request(ollama):
    assert await ollama.embed_documents([]) == []  # no respx mock: a request would hit the network guard


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(404, json={"error": 'model "qwen3-embedding:4b" not found'}), "ollama pull qwen3-embedding:4b"),
        (httpx.Response(400, json={"error": "the input length exceeds the context length"}), "exceeds the context length"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "returned 502"),
        (httpx.Response(200, text="not json"), "non-JSON"),
        (httpx.Response(200, json=["not", "an", "object"]), "returned no embeddings"),
        (httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3]] * 2}), "2 embeddings for 1 inputs"),
        (httpx.Response(200, json={"embeddings": [[0.1] * 2560]}), "length 2560, expected 64"),
        (httpx.Response(200, json={"embeddings": [[0.1] * 63 + ["x"]]}), "non-numeric"),
        (httpx.Response(200, json={"embeddings": [[0.1] * 63 + [True]]}), "non-numeric"),
    ],
)
@respx.mock
async def test_bad_responses_raise_adapter_error(ollama, response, message):
    respx.post(f"{BASE}/api/embed").mock(return_value=response)
    with pytest.raises(AdapterError, match=message):
        await ollama.embed_query("q")


@respx.mock
async def test_unreachable_ollama(ollama):
    respx.post(f"{BASE}/api/embed").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(AdapterError, match="is it running"):
        await ollama.embed_query("q")


async def test_address_comes_from_environment():
    p = OllamaEmbeddingProvider.from_config(CFG, {"OLLAMA_URL": "http://ollama:11434/"})
    assert p._base_url == "http://ollama:11434"
    await p.aclose()
    p = OllamaEmbeddingProvider.from_config(CFG, {})
    assert p._base_url == DEFAULT_URL
    await p.aclose()
