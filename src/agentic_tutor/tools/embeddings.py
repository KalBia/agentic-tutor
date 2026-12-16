"""Embeddings: text → vectors (Report B §10.2, semantic search over the BWB).

* :class:`OpenAICompatibleEmbedder` — the ``POST {base_url}/embeddings`` endpoint
  of any OpenAI-compatible server (LM Studio, Ollama, vLLM, OpenAI itself):
  ``{"model": ..., "input": [texts]}`` → ``{"data": [{"index": i,
  "embedding": [...]}]}``. Texts are sent in batches.
* :class:`HashingEmbedder` — deterministic offline fallback: a bag of words
  hashed into a fixed number of dimensions, L2-normalised. It knows nothing
  about synonyms, but the same text always gives the same vector, so tests and
  offline work are reproducible.

:func:`make_embedder` picks the real embedder when ``EMBEDDINGS_MODEL`` is set
and the fallback otherwise.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Self

import httpx

from agentic_tutor.config import Settings

DEFAULT_BATCH_SIZE = 32
DEFAULT_DIMENSION = 256

_WORD_RE = re.compile(r"\w+", re.UNICODE)


class Embedder(Protocol):
    #: Vector size, ``None`` until known (a server embedder learns it from its
    #: first response).
    dimension: int | None

    def embed(self, texts: list[str]) -> list[list[float]]:
        """One vector per text, in the same order.

        A text without any word may give the zero vector, which has no
        direction: skip it rather than store or search with it (the pgvector
        repository refuses it).
        """
        ...


class EmbeddingError(RuntimeError):
    """The embeddings endpoint could not be reached or answered unusable data."""


# ---------------------------------------------------------------------------
# OpenAI-compatible endpoint
# ---------------------------------------------------------------------------


class OpenAICompatibleEmbedder:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        batch_size: int = DEFAULT_BATCH_SIZE,
        timeout: float = 60.0,
        client: httpx.Client | None = None,
    ):
        if batch_size <= 0:
            raise ValueError(f"batch_size must be positive, got {batch_size}")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.batch_size = batch_size
        self.dimension: int | None = None
        # A client given by the caller stays theirs (tests inject a MockTransport).
        self._own_client = None if client else httpx.Client(timeout=timeout)
        self._client = client or self._own_client

    def close(self) -> None:
        if self._own_client is not None:
            self._own_client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Vectors for ``texts`` (one request per batch of ``batch_size``)."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors += self._embed_batch(texts[start : start + self.batch_size])
        return vectors

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        url = f"{self.base_url}/embeddings"
        payload = {"model": self.model, "input": batch}
        headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            response = self._client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text.strip().replace("\n", " ")[:200]
            raise EmbeddingError(
                f"Embeddings: HTTP {exc.response.status_code} from {url}"
                + (f" — {detail}" if detail else "")
            ) from exc
        except httpx.HTTPError as exc:
            raise EmbeddingError(f"Embeddings: request to {url} failed — {exc}") from exc
        except ValueError as exc:  # not JSON
            raise EmbeddingError(f"Embeddings: unreadable response from {url}") from exc

        items = body.get("data") if isinstance(body, dict) else None
        if not isinstance(items, list) or len(items) != len(batch):
            raise EmbeddingError(
                f"Embeddings: expected {len(batch)} vectors from {url}, got "
                f"{len(items) if isinstance(items, list) else type(items).__name__}"
            )
        vectors = [_vector(item, url) for item in items]
        # Servers may return the vectors out of order; "index" restores it.
        if all(isinstance(item, dict) and "index" in item for item in items):
            indexes = [item["index"] for item in items]
            if sorted(indexes) != list(range(len(batch))):
                raise EmbeddingError(f"Embeddings: unexpected indexes {indexes} from {url}")
            vectors = [vector for _, vector in sorted(zip(indexes, vectors))]
        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise EmbeddingError(f"Embeddings: mixed vector sizes {sorted(dimensions)} from {url}")
        self.dimension = dimensions.pop()
        return vectors


def _vector(item, url: str) -> list[float]:
    try:
        vector = [float(value) for value in item["embedding"]]
    except (TypeError, KeyError, ValueError) as exc:
        raise EmbeddingError(f"Embeddings: malformed vector from {url}") from exc
    if not vector or not all(math.isfinite(value) for value in vector):
        raise EmbeddingError(f"Embeddings: empty or non-finite vector from {url}")
    return vector


# ---------------------------------------------------------------------------
# Offline fallback
# ---------------------------------------------------------------------------


class HashingEmbedder:
    """Bag of words hashed into ``dim`` dimensions (feature hashing).

    Every lower-cased word is mapped to one dimension by ``blake2b`` and adds
    ``+1`` or ``-1`` (a second hash bit), which keeps unrelated words from
    piling positive mass on the same coordinates. The vector is then
    L2-normalised, so dot products are cosine similarities. A text without any
    word gives the zero vector (it cannot be normalised).
    """

    def __init__(self, dimension: int = DEFAULT_DIMENSION):
        if dimension <= 0:
            raise ValueError(f"dimension must be positive, got {dimension}")
        self.dimension = dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in _WORD_RE.findall(text.lower()):
            digest = hashlib.blake2b(word.encode("utf-8"), digest_size=8).digest()
            hashed = int.from_bytes(digest, "big")
            vector[hashed % self.dimension] += -1.0 if hashed >> 63 else 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            return vector
        return [value / norm for value in vector]


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def make_embedder(settings: Settings) -> Embedder:
    """The endpoint embedder when ``EMBEDDINGS_MODEL`` is configured, else the
    deterministic :class:`HashingEmbedder`."""
    if not settings.embeddings_model:
        return HashingEmbedder(settings.embeddings_hashing_dim)
    return OpenAICompatibleEmbedder(
        # Unset embeddings-specific values fall back to the chat endpoint's.
        base_url=settings.embeddings_base_url or settings.base_url,
        api_key=settings.embeddings_api_key or settings.api_key,
        model=settings.embeddings_model,
        batch_size=settings.embeddings_batch_size,
        timeout=settings.embeddings_timeout,
    )
