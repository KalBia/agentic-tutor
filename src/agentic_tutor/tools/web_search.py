"""Web search for the Researcher (Report B §10.2: "internet search API").

Two layers:

* :class:`WebSearch` — a search engine client returning :class:`SearchResult`
  records (title, URL, snippet). :class:`TavilySearch` and :class:`BraveSearch`
  implement it for the two supported providers.
* :class:`WebMaterialSearch` — adapts a web search to the existing
  :class:`~agentic_tutor.tools.search.MaterialSearch` protocol: it runs the
  query, downloads the top result pages, extracts their text and returns them
  as external :class:`~agentic_tutor.ontology.Material` chunks.

:func:`make_material_search` wires the provider chosen in the settings and
falls back to the deterministic :class:`StaticCatalogSearch` when no provider
or API key is configured, so tests and offline work keep functioning.

Provider APIs (checked against their documentation):

* Tavily — ``POST https://api.tavily.com/search`` with a Bearer token; the
  JSON body carries ``query`` and ``max_results``; results are in
  ``results[].title / url / content``.
* Brave Search — ``GET https://api.search.brave.com/res/v1/web/search`` with
  the ``X-Subscription-Token`` header; ``q`` and ``count`` are query
  parameters; results are in ``web.results[].title / url / description``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Protocol, Self

import httpx

from agentic_tutor.config import Settings
from agentic_tutor.ontology import Material, SourceType
from agentic_tutor.storage.knowledge_base import tokens
from agentic_tutor.tools.chunking import DEFAULT_OVERLAP, MAX_CHUNK_CHARS, chunk_text
from agentic_tutor.tools.parsers import fetch_url, parse_file
from agentic_tutor.tools.search import MaterialSearch, StaticCatalogSearch

logger = logging.getLogger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"

#: Both providers return at most 20 results per request.
MAX_RESULTS_PER_REQUEST = 20

#: A page whose extracted text is shorter than this is replaced by the search
#: snippet (paywalls, JS-only pages, cookie walls).
MIN_PAGE_CHARS = 200


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


class SearchError(RuntimeError):
    """The search provider could not be reached or rejected the request."""


class WebSearch(Protocol):
    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]: ...


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


class _HttpSearch:
    _name = "search"
    #: Longer queries are rejected, and a goal or a question of a student may be much longer.
    _max_query_chars: int
    _max_query_words: int | None = None

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
    ):
        if not api_key:
            raise ValueError(f"{self._name}: an API key is required")
        self._api_key = api_key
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

    def _clip(self, query: str) -> str:
        words = query.split()[: self._max_query_words]
        text = " ".join(words)
        if len(text) <= self._max_query_chars:
            return text
        clipped = text[: self._max_query_chars + 1].rpartition(" ")[0]
        return clipped or text[: self._max_query_chars]  # one endless word

    def _request_json(self, method: str, url: str, **kwargs) -> dict:
        try:
            response = self._client.request(method, url, **kwargs)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text.strip().replace("\n", " ")[:200]
            raise SearchError(
                f"{self._name}: HTTP {exc.response.status_code} for {url}"
                + (f" — {detail}" if detail else "")
            ) from exc
        except httpx.HTTPError as exc:
            raise SearchError(f"{self._name}: request to {url} failed — {exc}") from exc
        except ValueError as exc:  # not JSON
            raise SearchError(f"{self._name}: unreadable response from {url}") from exc
        if not isinstance(payload, dict):
            raise SearchError(f"{self._name}: unexpected response from {url}")
        return payload


class TavilySearch(_HttpSearch):
    """Tavily Search REST API (``https://docs.tavily.com/documentation/api-reference/endpoint/search``)."""

    _name = "tavily"
    _max_query_chars = 1400  # the documentation: under 1500

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        if limit <= 0:
            return []
        payload = self._request_json(
            "POST",
            TAVILY_SEARCH_URL,
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={
                "query": self._clip(query),
                "max_results": min(limit, MAX_RESULTS_PER_REQUEST),
                "search_depth": "basic",
                "include_answer": False,
                "include_raw_content": False,
            },
        )
        return _results(payload.get("results"), snippet_key="content")


class BraveSearch(_HttpSearch):
    """Brave Search API, web results only (``https://api-dashboard.search.brave.com/api-reference/web/search/get``)."""

    _name = "brave"
    _max_query_chars = 400
    _max_query_words = 50

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        if limit <= 0:
            return []
        payload = self._request_json(
            "GET",
            BRAVE_SEARCH_URL,
            headers={
                "X-Subscription-Token": self._api_key,
                "Accept": "application/json",
            },
            params={
                "q": self._clip(query),
                "count": min(limit, MAX_RESULTS_PER_REQUEST),
                "result_filter": "web",
                "text_decorations": "false",  # plain snippets, no <strong> tags
            },
        )
        web = payload.get("web")
        return _results(web.get("results") if isinstance(web, dict) else None, snippet_key="description")


def _results(items, *, snippet_key: str) -> list[SearchResult]:
    if not isinstance(items, list):
        return []
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        results.append(
            SearchResult(
                title=str(item.get("title") or "").strip(),
                url=url,
                snippet=_plain(str(item.get(snippet_key) or "")),
            )
        )
    return results


#: ``SEARCH_PROVIDER`` value → client class.
PROVIDERS: dict[str, type[_HttpSearch]] = {"tavily": TavilySearch, "brave": BraveSearch}

_TAG_RE = re.compile(r"<[^>]+>")


def _plain(text: str) -> str:
    return _TAG_RE.sub("", text).strip()


# ---------------------------------------------------------------------------
# MaterialSearch adapter
# ---------------------------------------------------------------------------


class WebMaterialSearch:
    """`:class:`MaterialSearch` backed by a web search and the pages it finds.

    Each result page is downloaded, converted to text and split into chunks;
    every chunk becomes one external ``Material`` whose ``source`` is the page
    URL (``<url>#i`` when a page yields several) and whose id is derived from
    that source (:func:`material_id`). A page that cannot be fetched or has too
    little text contributes its search snippet instead. At most ``limit``
    materials are returned: the best chunk of every page in the engine's
    ranking order, then the second best chunks, and so on (:func:`_best_first`).
    Lists of exercises and syllabuses go to the end (:func:`_teaches_little`).

    A failing search request raises :class:`SearchError`. The Researcher goes on
    without external materials, but must know that they were not looked for.
    """

    def __init__(
        self,
        web_search: WebSearch,
        *,
        client: httpx.Client | None = None,
        max_chars: int = MAX_CHUNK_CHARS,
        overlap: int = DEFAULT_OVERLAP,
        timeout: float = 30.0,
    ):
        self.web_search = web_search
        self._own_client = None if client else httpx.Client(timeout=timeout, follow_redirects=True)
        self._client = client or self._own_client
        self.max_chars = max_chars
        self.overlap = overlap

    def close(self) -> None:
        if self._own_client is not None:
            self._own_client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def search(self, subject: str, query: str, *, limit: int = 5) -> list[Material]:
        """The subject only narrows the search: "równania Bernoulliego" are a topic of both
        differential equations and fluid mechanics. Whether a page is relevant is checked by
        the Reviewer."""
        if limit <= 0:
            return []
        results = self.web_search.search(f"{query} ({subject})", limit=limit)

        materials: list[Material] = []
        pages: list[tuple[SearchResult, list[str], list[int]]] = []
        seen: set[str] = set()
        # First round: one material per page, fetching pages lazily in ranking order,
        # so one long page cannot take every slot.
        for result in results:
            if len(materials) >= limit:
                break
            if result.url in seen:
                continue
            seen.add(result.url)
            chunks = self._page_chunks(result)
            if chunks:
                order = _best_first(chunks, query, result.snippet)
                pages.append((result, chunks, order))
                materials.append(_material(result, chunks, order[0]))
        # Later rounds: the next best chunk of every page, still in ranking order.
        turn = 1
        while len(materials) < limit and any(turn < len(chunks) for _, chunks, _ in pages):
            for result, chunks, order in pages:
                if turn < len(chunks) and len(materials) < limit:
                    materials.append(_material(result, chunks, order[turn]))
            turn += 1
        return sorted(materials, key=_teaches_little)  # stable: False first

    def _page_chunks(self, result: SearchResult) -> list[str]:
        text = self._page_text(result.url)
        if len(text) < MIN_PAGE_CHARS:
            text = result.snippet
        return chunk_text(text, max_chars=self.max_chars, overlap=self.overlap)

    def _page_text(self, url: str) -> str:
        """Readable text of a web page, or ``""`` when it cannot be used."""
        try:
            body, content_type = fetch_url(url, client=self._client)
            return parse_file(url, body, content_type=content_type).strip()
        except ValueError as exc:  # MaterialError: download or parsing failed
            logger.warning("Skipping search result %s: %s", url, exc)
            return ""


def _best_first(chunks: list[str], query: str, snippet: str) -> list[int]:
    """Indexes of ``chunks``, the most relevant first; equal ones keep the order of the page.

    A page usually starts with a menu or a title page, so its first chunk teaches nothing.
    The snippet is what the search engine found relevant on the page. It also helps with PDF
    files whose Polish letters are damaged: the words of the query do not match there, while
    the snippet is damaged in the same way.
    """
    wanted = [words for words in (tokens(query), tokens(snippet)) if words]

    def relevance(index: int) -> float:
        found = tokens(chunks[index])
        return sum(len(words & found) / len(words) for words in wanted)

    return sorted(range(len(chunks)), key=relevance, reverse=True)


_EXERCISE_RE = re.compile(r"\b(?:zadanie|zad\.|ćwiczenie|exercise)\s*\d", re.IGNORECASE)
# A heading, unlike "znajdź rozwiązanie." in an exercise; "Rozwi ˛azanie" comes from damaged PDF files.
_SOLUTION_RE = re.compile(r"\b(?:Rozwi\W{0,3}[ąa]zani[ea]|ROZWIĄZANI[EA]|Odpowied[zź]i?|Solutions?)\b")
_SYLLABUS_RE = re.compile(r"syl+abus|treści merytoryczne|efekty uczenia|\bECTS\b", re.IGNORECASE)


def _teaches_little(material: Material) -> bool:
    """Exercises without solutions and course descriptions, which the Reviewer rejects.

    Three rejections end the search (Report B, licznikPrób), so in front they would take the
    chance from the pages that explain the topic. It is a guess, so nothing is dropped here.
    """
    text = material.content
    if _SYLLABUS_RE.search(text):
        return True
    return len(_EXERCISE_RE.findall(text)) >= 2 and not _SOLUTION_RE.search(text)


def material_id(source: str) -> str:
    """Stable id of a web material, derived from its ``source`` (URL, ``#i`` per chunk).

    The Reviewer records a rejection under the material id and the Researcher
    skips rejected ids (Report B, BADACZ: a rejected material is never sent
    again), so the same page must get the same id in every search and session.
    """
    return "web-" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def _material(result: SearchResult, chunks: list[str], index: int) -> Material:
    """Chunk ``index`` of a result page as an external material."""
    single = len(chunks) == 1
    source = result.url if single else f"{result.url}#{index + 1}"
    return Material(
        id=material_id(source),
        title=result.title if single else f"{result.title} (część {index + 1})",
        content=chunks[index],
        source=source,
        source_type=SourceType.EXTERNAL,
    )


# ---------------------------------------------------------------------------
# Factories
# ---------------------------------------------------------------------------


def make_web_search(settings: Settings) -> WebSearch | None:
    """The web search named by ``SEARCH_PROVIDER`` when its API key is set,
    otherwise ``None``."""
    factory = PROVIDERS.get(settings.search_provider)
    if factory is None:
        return None
    key = {"tavily": settings.tavily_api_key, "brave": settings.brave_api_key}[settings.search_provider]
    if not key:
        logger.warning(
            "SEARCH_PROVIDER=%s but its API key is not set; using the static catalog",
            settings.search_provider,
        )
        return None
    return factory(key, timeout=settings.search_timeout)


def make_material_search(settings: Settings) -> MaterialSearch:
    """Web search when a provider *and* its key are configured, otherwise
    :class:`StaticCatalogSearch` (offline, deterministic)."""
    web_search = make_web_search(settings)
    if web_search is None:
        return StaticCatalogSearch()
    return WebMaterialSearch(
        web_search,
        max_chars=settings.chunk_max_chars,
        overlap=settings.chunk_overlap,
        timeout=settings.search_timeout,
    )
