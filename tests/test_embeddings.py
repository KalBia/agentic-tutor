"""Both embedders: request format and batching (mocked endpoint), determinism, size, normalisation."""

from __future__ import annotations

import math

import httpx
import pytest

from agentic_tutor.config import Settings
from agentic_tutor.tools.embeddings import (
    EmbeddingError,
    HashingEmbedder,
    OpenAICompatibleEmbedder,
    make_embedder,
)

DIM = 3


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _embedder(handler, **kwargs) -> OpenAICompatibleEmbedder:
    options = {"base_url": "http://localhost:1234/v1", "api_key": "lm-studio", "model": "nomic"}
    return OpenAICompatibleEmbedder(client=_client(handler), **{**options, **kwargs})


def _echo_handler(requests: list, *, shuffle: bool = False) -> httpx.Client:
    """A server that encodes every text as ``[len(text), 1.0, 0.5]``."""

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        payload = json.loads(request.content)
        requests.append((request, payload))
        data = [
            {"index": i, "embedding": [float(len(text)), 1.0, 0.5]} for i, text in enumerate(payload["input"])
        ]
        if shuffle:
            data.reverse()
        return httpx.Response(200, json={"object": "list", "model": payload["model"], "data": data,
                                        "usage": {"prompt_tokens": 3, "total_tokens": 3}})

    return _client(handler)


# --- OpenAI-compatible embedder ------------------------------------------------


def test_request_follows_the_openai_embeddings_format():
    requests = []
    embedder = OpenAICompatibleEmbedder(client=_echo_handler(requests), base_url="http://localhost:1234/v1/",
                                        api_key="secret", model="nomic-embed")
    assert embedder.dimension is None
    vectors = embedder.embed(["ab", "abc"])
    request, payload = requests[0]
    assert request.method == "POST" and str(request.url) == "http://localhost:1234/v1/embeddings"
    assert request.headers["authorization"] == "Bearer secret"
    assert payload == {"model": "nomic-embed", "input": ["ab", "abc"]}
    assert vectors == [[2.0, 1.0, 0.5], [3.0, 1.0, 0.5]]
    assert embedder.dimension == DIM


def test_vectors_are_restored_to_input_order_from_the_index_field():
    requests = []
    embedder = OpenAICompatibleEmbedder(client=_echo_handler(requests, shuffle=True), base_url="http://x/v1",
                                        api_key="k", model="m")
    assert embedder.embed(["a", "bb", "ccc"]) == [[1.0, 1.0, 0.5], [2.0, 1.0, 0.5], [3.0, 1.0, 0.5]]


def test_texts_are_sent_in_batches():
    requests = []
    embedder = OpenAICompatibleEmbedder(client=_echo_handler(requests), base_url="http://x/v1", api_key="k",
                                        model="m", batch_size=2)
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]
    assert embedder.embed(texts) == [[float(len(t)), 1.0, 0.5] for t in texts]
    assert [payload["input"] for _, payload in requests] == [["a", "bb"], ["ccc", "dddd"], ["eeeee"]]


def test_empty_input_makes_no_request():
    calls = []
    assert _embedder(lambda request: calls.append(request)).embed([]) == []
    assert calls == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": {"message": "bad key"}}),
        httpx.Response(200, json={"data": []}),  # no vector for the text sent
        httpx.Response(200, json={"data": "junk"}),
        httpx.Response(200, json={"data": [{"embedding": "junk"}]}),  # not a list of numbers
        httpx.Response(200, json={"data": [{"embedding": [1.0, "x"]}]}),
        httpx.Response(200, text='{"data": [{"embedding": [1.0, NaN]}]}'),  # non-finite number
        httpx.Response(200, json={"data": [{"embedding": [1.0, 2.0]}, {"embedding": [1.0]}]}),  # mixed sizes
        httpx.Response(200, json={"data": [{"index": 5, "embedding": [1.0]}]}),
        httpx.Response(200, text="<html>not json</html>"),
    ],
)
def test_bad_responses_are_embedding_errors(response):
    embedder = _embedder(lambda request: response)
    with pytest.raises(EmbeddingError):
        embedder.embed(["tekst"])


def test_network_error_is_an_embedding_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(EmbeddingError, match="connection refused"):
        _embedder(handler).embed(["tekst"])


def test_non_positive_batch_size_is_rejected():
    with pytest.raises(ValueError, match="batch_size"):
        OpenAICompatibleEmbedder(base_url="http://x/v1", api_key="k", model="m", batch_size=0)


# --- hashing fallback ----------------------------------------------------------


def _norm(vector: list[float]) -> float:
    return math.sqrt(sum(value * value for value in vector))


def test_hashing_embedder_is_deterministic_and_ordered():
    embedder = HashingEmbedder(64)
    texts = ["Residuum funkcji", "Szereg Laurenta", "Residuum funkcji"]
    first, second, third = embedder.embed(texts)
    assert first == third
    assert first != second
    assert first == HashingEmbedder(64).embed(["Residuum funkcji"])[0]
    assert embedder.embed(texts) != [first, first, first]


def test_hashing_embedder_has_the_requested_dimension_and_unit_norm():
    for dimension in (1, 16, 256):
        vectors = HashingEmbedder(dimension).embed(["Ala ma kota", "Kot ma Alę"])
        assert all(len(vector) == dimension for vector in vectors)
        assert all(math.isclose(_norm(vector), 1.0) for vector in vectors)
    assert HashingEmbedder().dimension == 256


def test_hashing_embedder_is_case_and_punctuation_insensitive_but_word_sensitive():
    embedder = HashingEmbedder(256)
    base, = embedder.embed(["Residua, bieguny!"])
    assert embedder.embed(["residua BIEGUNY"])[0] == base
    assert embedder.embed(["residua"])[0] != base
    assert embedder.embed(["całka"])[0] != base


def test_hashing_embedder_keeps_related_texts_closer_than_unrelated_ones():
    embedder = HashingEmbedder(512)
    query, related, unrelated = embedder.embed(["residua funkcji", "residua i bieguny funkcji", "przepisy na szpinak"])
    assert _dot(query, related) > _dot(query, unrelated)


def test_hashing_embedder_gives_the_zero_vector_to_text_without_words():
    empty, punctuation, digits = HashingEmbedder(8).embed(["", " ... ", "123 456 !!!"])
    assert empty == punctuation == [0.0] * 8
    assert math.isclose(_norm(digits), 1.0)  # numbers are words


def test_hashing_embedder_uses_both_signs():
    embedder = HashingEmbedder(64)
    vector, = embedder.embed([" ".join(f"słowo{i}" for i in range(200))])
    assert any(value < 0 for value in vector) and any(value > 0 for value in vector)


def test_non_positive_dimension_is_rejected():
    with pytest.raises(ValueError, match="dimension"):
        HashingEmbedder(0)


# --- factory ---------------------------------------------------------------------


def test_factory_uses_the_hashing_fallback_without_a_model():
    embedder = make_embedder(Settings(embeddings_hashing_dim=32))
    assert isinstance(embedder, HashingEmbedder) and embedder.dimension == 32


def test_factory_uses_the_endpoint_when_a_model_is_configured():
    settings = Settings(
        embeddings_model="nomic-embed",
        embeddings_base_url="http://other:8080/v1",
        embeddings_api_key="other-key",
        embeddings_batch_size=8,
        embeddings_timeout=5,
    )
    embedder = make_embedder(settings)
    assert isinstance(embedder, OpenAICompatibleEmbedder)
    assert (embedder.base_url, embedder.model, embedder.batch_size) == ("http://other:8080/v1", "nomic-embed", 8)
    embedder.close()


def test_factory_defaults_to_the_chat_endpoint_settings():
    settings = Settings(base_url="http://localhost:1234/v1", api_key="lm-studio", embeddings_model="m")
    embedder = make_embedder(settings)
    assert isinstance(embedder, OpenAICompatibleEmbedder)
    assert (embedder.base_url, embedder.api_key) == ("http://localhost:1234/v1", "lm-studio")
    embedder.close()


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("EMBEDDINGS_MODEL", "nomic-embed")
    monkeypatch.setenv("EMBEDDINGS_BASE_URL", "http://other:8080/v1")
    monkeypatch.setenv("EMBEDDINGS_API_KEY", "k")
    monkeypatch.setenv("EMBEDDINGS_BATCH_SIZE", "4")
    monkeypatch.setenv("EMBEDDINGS_HASHING_DIM", "64")
    settings = Settings.from_env()
    assert settings.embeddings_model == "nomic-embed"
    assert settings.embeddings_base_url == "http://other:8080/v1"
    assert (settings.embeddings_batch_size, settings.embeddings_hashing_dim) == (4, 64)


def test_invalid_embedding_settings_are_rejected(monkeypatch):
    monkeypatch.setenv("EMBEDDINGS_BATCH_SIZE", "0")
    with pytest.raises(ValueError, match="EMBEDDINGS_BATCH_SIZE"):
        Settings.from_env()
