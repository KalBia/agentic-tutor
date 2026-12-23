"""Runtime configuration, read from environment variables (and ``.env``)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional convenience
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


#: Values accepted for ``SEARCH_PROVIDER`` ("none": static catalog, no network).
SEARCH_PROVIDERS = frozenset({"tavily", "brave", "none"})


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    # OpenAI-compatible endpoint (LM Studio by default, as in the demos).
    model_name: str = "qwen/qwen3-4b"
    base_url: str = "http://localhost:1234/v1"
    api_key: str = field(default="lm-studio", repr=False)
    temperature: float = 0.0
    timeout: int = 120

    # Report B §10.2: the Reviewer should use a different model, or at least a
    # different prompt, than the Researcher to limit correlated errors.
    reviewer_model_name: str | None = None

    # Where per-subject persistent resources (BWB, verdict registry) live.
    data_dir: Path = Path(".data")

    # Organisation rules.
    max_attempts: int = 3  # rule 11 / D3: licznik prób ≤ 3
    max_interview_questions: int = 3  # rule 15: number of questions ≥ 0
    max_gaps: int = 5
    max_steps_per_gap: int = 4  # implementation guard, see docs/design.md
    coverage_min_score: float = 0.5  # keyword-overlap threshold for "covered" (≈ 2 hits)

    # External web search for the Researcher: provider ∈ {tavily, brave, none};
    # "none" (or a missing API key) keeps the deterministic static catalog.
    search_provider: str = "none"
    tavily_api_key: str | None = field(default=None, repr=False)
    brave_api_key: str | None = field(default=None, repr=False)
    search_timeout: int = 20  # seconds, per HTTP request

    # Splitting of course documents and web pages into materials.
    chunk_max_chars: int = 1500
    chunk_overlap: int = 0  # characters repeated at the start of consecutive chunks

    # Embeddings (semantic search over the BWB). Without EMBEDDINGS_MODEL the
    # deterministic offline HashingEmbedder is used; base URL and API key fall
    # back to the OpenAI-compatible endpoint above when left unset.
    embeddings_model: str | None = None
    embeddings_base_url: str | None = None
    embeddings_api_key: str | None = field(default=None, repr=False)
    embeddings_batch_size: int = 32  # texts per request
    embeddings_timeout: int = 60  # seconds, per request
    embeddings_hashing_dim: int = 256  # vector size of the HashingEmbedder fallback

    def __post_init__(self) -> None:
        provider = self.search_provider.strip().lower()
        object.__setattr__(self, "search_provider", provider)
        if provider not in SEARCH_PROVIDERS:
            raise ValueError(
                f"SEARCH_PROVIDER={self.search_provider!r} is unknown — use one of {sorted(SEARCH_PROVIDERS)}"
            )
        if not 1 <= self.max_attempts <= 3:
            raise ValueError("MAX_ATTEMPTS must be 1, 2 or 3 (Report B: 0 ≤ licznikPrób ≤ 3)")
        if not 0 <= self.chunk_overlap < self.chunk_max_chars:
            raise ValueError("CHUNK_OVERLAP must satisfy 0 <= CHUNK_OVERLAP < CHUNK_MAX_CHARS")
        if self.embeddings_batch_size <= 0 or self.embeddings_hashing_dim <= 0:
            raise ValueError("EMBEDDINGS_BATCH_SIZE and EMBEDDINGS_HASHING_DIM must be positive")

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            model_name=os.getenv("MODEL_NAME", cls.model_name),
            base_url=os.getenv("OPENAI_BASE_URL", cls.base_url),
            api_key=os.getenv("OPENAI_API_KEY", cls.api_key),
            temperature=float(os.getenv("TEMPERATURE", cls.temperature)),
            timeout=_int("LLM_TIMEOUT", cls.timeout),
            reviewer_model_name=os.getenv("REVIEWER_MODEL_NAME") or None,
            data_dir=Path(os.getenv("TUTOR_DATA_DIR", str(cls.data_dir))),
            max_attempts=_int("MAX_ATTEMPTS", cls.max_attempts),
            max_interview_questions=_int("MAX_INTERVIEW_QUESTIONS", cls.max_interview_questions),
            max_gaps=_int("MAX_GAPS", cls.max_gaps),
            max_steps_per_gap=_int("MAX_STEPS_PER_GAP", cls.max_steps_per_gap),
            search_provider=os.getenv("SEARCH_PROVIDER", cls.search_provider),
            tavily_api_key=os.getenv("TAVILY_API_KEY") or None,
            brave_api_key=os.getenv("BRAVE_API_KEY") or None,
            search_timeout=_int("SEARCH_TIMEOUT", cls.search_timeout),
            chunk_max_chars=_int("CHUNK_MAX_CHARS", cls.chunk_max_chars),
            chunk_overlap=_int("CHUNK_OVERLAP", cls.chunk_overlap),
            embeddings_model=os.getenv("EMBEDDINGS_MODEL") or None,
            embeddings_base_url=os.getenv("EMBEDDINGS_BASE_URL") or None,
            embeddings_api_key=os.getenv("EMBEDDINGS_API_KEY") or None,
            embeddings_batch_size=_int("EMBEDDINGS_BATCH_SIZE", cls.embeddings_batch_size),
            embeddings_timeout=_int("EMBEDDINGS_TIMEOUT", cls.embeddings_timeout),
            embeddings_hashing_dim=_int("EMBEDDINGS_HASHING_DIM", cls.embeddings_hashing_dim),
        )
