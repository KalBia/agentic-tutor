"""Web search clients (Tavily, Brave) and the MaterialSearch adapter.

No network: ``httpx.MockTransport`` answers both the search APIs and the pages.
"""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import SUBJECT, FakeLLM

from agentic_tutor.acl import GaiaProtocol
from agentic_tutor.agents.researcher import ResearcherAgent
from agentic_tutor.agents.reviewer import ReviewerAgent
from agentic_tutor.config import Settings
from agentic_tutor.ontology import SourceType, SupplementRequest
from agentic_tutor.tools.search import StaticCatalogSearch
from agentic_tutor.tools.web_search import (
    TAVILY_SEARCH_URL,
    BraveSearch,
    SearchError,
    SearchResult,
    TavilySearch,
    WebMaterialSearch,
    make_material_search,
    make_web_search,
    material_id,
)

PAGE = "<html><body><p>Residuum to współczynnik a_-1.</p><p>{}</p></body></html>".format
LONG_BODY = " ".join(f"Akapit {i} o residuach i biegunach." for i in range(12))  # > MIN_PAGE_CHARS

TAVILY_RESPONSE = {
    "query": "residua",
    "results": [
        {"title": "Residua — wykład", "url": "https://example.org/wyklad", "content": "Zdefiniujmy residuum..."},
        {"title": "Bieguny", "url": "https://example.org/bieguny", "content": "Biegun rzędu n..."},
        {"title": "Niepotrzebne", "url": "https://example.org/never-fetched", "content": "..."},
    ],
    "response_time": 0.4,
}
BRAVE_RESPONSE = {
    "query": {"original": "residua"},
    "web": {
        "type": "search",
        "results": [
            {"title": "Residua — wykład", "url": "https://example.org/wyklad", "description": "Zdefiniujmy residuum..."},
            {
                "title": "Bieguny",
                "url": "https://example.org/bieguny",
                "description": "Biegun <strong>rzędu</strong> n...",
                "extra_snippets": ["ignored"],
            },
        ],
    },
}


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _tavily(handler) -> TavilySearch:
    return TavilySearch("tvly-test-key", client=_client(handler))


def _brave(handler) -> BraveSearch:
    return BraveSearch("brave-test-key", client=_client(handler))


# --- Tavily ------------------------------------------------------------------


def test_tavily_sends_a_bearer_request_and_parses_results():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=TAVILY_RESPONSE)

    results = _tavily(handler).search("residua", limit=3)
    request = requests[0]
    assert request.method == "POST" and str(request.url) == TAVILY_SEARCH_URL
    assert request.headers["authorization"] == "Bearer tvly-test-key"
    body = json.loads(request.content)
    assert "tvly-test-key" not in request.content.decode()  # the key travels in the header only
    assert body == {
        "query": "residua",
        "max_results": 3,
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
    }
    assert results == [
        SearchResult("Residua — wykład", "https://example.org/wyklad", "Zdefiniujmy residuum..."),
        SearchResult("Bieguny", "https://example.org/bieguny", "Biegun rzędu n..."),
        SearchResult("Niepotrzebne", "https://example.org/never-fetched", "..."),
    ]


def test_tavily_limit_is_capped_at_what_the_api_accepts():
    limits = []

    def record(request: httpx.Request) -> httpx.Response:
        limits.append(json.loads(request.content)["max_results"])
        return httpx.Response(200, json=TAVILY_RESPONSE)

    _tavily(record).search("residua", limit=50)
    _tavily(record).search("residua", limit=7)
    assert limits == [20, 7]


def test_zero_limit_makes_no_request():
    calls = []
    assert _tavily(lambda request: calls.append(request)).search("residua", limit=0) == []
    assert calls == []



# --- Brave -------------------------------------------------------------------


def test_brave_sends_the_subscription_token_and_parses_web_results():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=BRAVE_RESPONSE)

    results = _brave(handler).search("residua", limit=5)
    request = requests[0]
    assert request.method == "GET"
    assert request.url.host == "api.search.brave.com"
    assert request.url.path == "/res/v1/web/search"
    assert dict(request.url.params) == {
        "q": "residua",
        "count": "5",
        "result_filter": "web",
        "text_decorations": "false",
    }
    assert request.headers["x-subscription-token"] == "brave-test-key"
    assert results == [
        SearchResult("Residua — wykład", "https://example.org/wyklad", "Zdefiniujmy residuum..."),
        SearchResult("Bieguny", "https://example.org/bieguny", "Biegun rzędu n..."),  # <strong> removed
    ]


def test_brave_response_without_web_results_is_empty():
    _brave(lambda request: httpx.Response(200, json={"query": {"original": "x"}}))
    assert _brave(lambda request: httpx.Response(200, json={"type": "search"})).search("x") == []


# --- both providers ----------------------------------------------------------

@pytest.mark.parametrize("factory", [_tavily, _brave], ids=["tavily", "brave"])
def test_http_error_is_a_search_error(factory):
    with pytest.raises(SearchError, match="HTTP 401"):
        factory(lambda request: httpx.Response(401, json={"detail": {"error": "Unauthorized"}})).search("x")


@pytest.mark.parametrize("factory", [_tavily, _brave], ids=["tavily", "brave"])
def test_network_error_is_a_search_error(factory):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(SearchError, match="connection refused"):
        factory(handler).search("x")


@pytest.mark.parametrize("factory", [_tavily, _brave], ids=["tavily", "brave"])
def test_unreadable_response_is_a_search_error(factory):
    with pytest.raises(SearchError, match="unreadable"):
        factory(lambda request: httpx.Response(200, text="<html>not json</html>")).search("x")


@pytest.mark.parametrize("factory", [_tavily, _brave], ids=["tavily", "brave"])
def test_malformed_result_entries_are_skipped(factory):
    response = httpx.Response(200, json={"results": [{"title": "no url"}, {"url": "https://e.org/x"}, "junk"],
                                         "web": {"results": [{"title": "no url"}, {"url": "https://e.org/x"}, "junk"]}})
    results = factory(lambda request: response).search("x")
    assert results == [SearchResult("", "https://e.org/x", "")]


@pytest.mark.parametrize("factory", [_tavily, _brave], ids=["tavily", "brave"])
def test_missing_api_key_is_rejected(factory):
    client = _client(lambda request: httpx.Response(500))  # never reached
    with pytest.raises(ValueError, match="API key"):
        (TavilySearch if factory is _tavily else BraveSearch)("", client=client)


# --- MaterialSearch adapter ---------------------------------------------------


def _adapter(handler, web_search=None) -> WebMaterialSearch:
    client = _client(handler)
    web_search = web_search or TavilySearch("tvly-test-key", client=client)
    return WebMaterialSearch(web_search, client=client)


def _routing_handler(request: httpx.Request) -> httpx.Response:
    """Tavily API + example.org pages: a long page, a missing page."""
    if request.url.host == "api.tavily.com":
        return httpx.Response(200, json=TAVILY_RESPONSE)
    if request.url.path == "/wyklad":
        return httpx.Response(200, text=PAGE(LONG_BODY), headers={"content-type": "text/html"})
    return httpx.Response(404, text="not found")


def test_web_material_search_fetches_pages_and_returns_external_materials():
    fetched = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.org":
            fetched.append(str(request.url))
        return _routing_handler(request)

    materials = _adapter(handler).search("Analiza zespolona", "residua", limit=5)
    # Pages are visited in the engine's ranking order; every result yields a material.
    assert fetched == [
        "https://example.org/wyklad",
        "https://example.org/bieguny",
        "https://example.org/never-fetched",
    ]
    assert len(materials) == 3
    assert all(m.source_type is SourceType.EXTERNAL for m in materials)
    assert all(m.topics == [] for m in materials)
    lecture = [m for m in materials if m.source.startswith("https://example.org/wyklad")]
    assert [m.source for m in lecture] == ["https://example.org/wyklad"]  # one chunk: fits in max_chars
    assert lecture[0].title == "Residua — wykład"
    assert "Akapit 11" in lecture[0].content and "<p>" not in lecture[0].content
    # The second page is missing: its search snippet is used instead of the page text.
    fallback = [m for m in materials if m.source == "https://example.org/bieguny"]
    assert [m.content for m in fallback] == ["Biegun rzędu n..."]
    assert [m.title for m in fallback] == ["Bieguny"]


def test_web_material_search_stops_at_the_limit():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return _routing_handler(request)

    materials = _adapter(handler).search("s", "residua", limit=1)
    assert len(materials) == 1
    assert calls == ["/search", "/wyklad"]  # the second page is not even downloaded


def test_web_material_search_limits_the_chunks_of_one_page():
    long_page = "<p>" + " ".join(f"Zdanie {i}." for i in range(400)) + "</p>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json={"results": TAVILY_RESPONSE["results"][:1]})
        return httpx.Response(200, text=long_page, headers={"content-type": "text/html"})

    adapter = _adapter(handler)
    adapter.max_chars = 200
    materials = adapter.search("s", "residua", limit=3)
    assert [m.source for m in materials] == [f"https://example.org/wyklad#{i}" for i in (1, 2, 3)]
    assert [m.title for m in materials] == [f"Residua — wykład (część {i})" for i in (1, 2, 3)]
    assert all(0 < len(m.content) <= 200 for m in materials)


def test_web_material_search_spreads_the_materials_over_the_pages():
    long_page = "<p>" + " ".join(f"Zdanie {i}." for i in range(400)) + "</p>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json=TAVILY_RESPONSE)
        body = long_page if request.url.path == "/wyklad" else PAGE(LONG_BODY)
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    adapter = _adapter(handler)
    adapter.max_chars = 500  # the long page has many chunks, the others one each
    materials = adapter.search("s", "residua", limit=5)
    assert [m.source for m in materials] == [
        "https://example.org/wyklad#1",
        "https://example.org/bieguny",
        "https://example.org/never-fetched",
        "https://example.org/wyklad#2",
        "https://example.org/wyklad#3",
    ]


MENU = " ".join(f"Dział {i}." for i in range(30))
FILLER = " ".join(f"Zdanie {i}." for i in range(30))


def _one_page(text: str, *, snippet: str, query: str, limit: int) -> list[str]:
    """Sources of the materials found on a single page of 300-character chunks."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            result = {"title": "Strona", "url": "https://example.org/s", "content": snippet}
            return httpx.Response(200, json={"results": [result]})
        return httpx.Response(200, text=text, headers={"content-type": "text/html"})

    adapter = _adapter(handler)
    adapter.max_chars = 300
    return [m.source.removeprefix("https://example.org/s") for m in adapter.search("s", query, limit=limit)]


def test_web_material_search_takes_what_answers_the_query_and_not_the_menu():
    page = f"<p>{MENU}</p><p>{FILLER}</p><p>Wartości własne macierzy to pierwiastki wielomianu.</p><p>Macierz.</p>"
    found = _one_page(page, snippet="", query="obliczać wartości własne macierzy", limit=2)
    # The chunk of the definition first, although the word forms differ; then the start of the page.
    assert found == ["#3", "#1"]


def test_web_material_search_follows_the_snippet_when_the_query_does_not_match():
    damaged = "r´ownanie Bernoulliego, kt´ore sprowadzamy podstawieniem"  # Polish letters lost in a PDF
    page = f"<p>{MENU}</p><p>{FILLER}</p><p>{damaged}</p>"
    assert _one_page(page, snippet=damaged, query="rozwiązywać zadania", limit=1) == ["#3"]


def test_long_snippet_does_not_outweigh_a_short_query():
    page = f"<p>{MENU}</p><p>Kwiaty, drzewa, krzewy, trawy. {FILLER}</p><p>Residuum funkcji. {FILLER}</p>"
    snippet = "Kwiaty drzewa krzewy trawy oraz paprocie mchy porosty grzyby glony"
    assert _one_page(page, snippet=snippet, query="residuum funkcji", limit=1) == ["#3"]


def test_web_material_search_narrows_the_query_with_the_subject():
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            asked.append(json.loads(request.content)["query"])
        return _routing_handler(request)

    _adapter(handler).search("Równania różniczkowe", "równania Bernoulliego", limit=1)
    assert asked == ["równania Bernoulliego (Równania różniczkowe)"]


def test_exercises_and_syllabuses_are_tried_last_but_not_dropped():
    pages = {
        "zadania": "Zadanie 1. Oblicz całkę. Zadanie 2. Znajdź rozwiązanie.",
        "sylabus": "Treści merytoryczne: residua, szeregi, całki.",
        "wyklad": "Residuum to współczynnik szeregu Laurenta.",
        "rozwiazane": "Zadanie 1. Oblicz całkę. Rozwiązanie: 2πi. Zadanie 2. Oblicz residuum. Rozwiązanie: 1.",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            results = [{"title": n, "url": f"https://example.org/{n}", "content": ""} for n in pages]
            return httpx.Response(200, json={"results": results})
        text = pages[request.url.path.strip("/")] + " Dalszy ciąg." * 20
        return httpx.Response(200, text=f"<p>{text}</p>", headers={"content-type": "text/html"})

    found = _adapter(handler).search("s", "residua", limit=4)
    assert [m.title for m in found] == ["wyklad", "rozwiazane", "zadania", "sylabus"]


def test_web_materials_get_ids_derived_from_their_source():
    first = _adapter(_routing_handler).search("s", "residua", limit=5)
    again = _adapter(_routing_handler).search("s", "residua", limit=5)
    assert [m.id for m in first] == [m.id for m in again]
    assert [m.id for m in first] == [material_id(m.source) for m in first]
    assert len({m.id for m in first}) == len(first)


def test_a_rejected_web_page_is_not_sent_again_in_a_later_cycle(kb):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json={"results": TAVILY_RESPONSE["results"][:1]})
        page = PAGE("NIE-NA-TEMAT " + LONG_BODY)  # the fake Reviewer rejects this as off-topic
        return httpx.Response(200, text=page, headers={"content-type": "text/html"})

    llm = FakeLLM()
    researcher = ResearcherAgent("s1", llm, _adapter(handler), kb, ReviewerAgent(SUBJECT, llm, kb))
    request = SupplementRequest(subject=SUBJECT, goal="residua", topic="residua")
    sent = []
    for _ in range(2):  # two requests of a session, or two sessions: the same search result
        _, exchanged = researcher.run_cycle(request)
        sent.append([
            m.content["material"]["source"]
            for m in exchanged
            if m.gaia_protocol is GaiaProtocol.PRZEKAZANIE_MATERIALOW
        ])
    assert sent == [["https://example.org/wyklad"], []]  # skipped: rejected in the register


def test_search_failure_is_not_mistaken_for_no_materials():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"detail": {"error": "slow down"}})

    with pytest.raises(SearchError):
        _adapter(handler).search("s", "residua")


@pytest.mark.parametrize("factory, chars, words", [(_tavily, 1500, 10**6), (_brave, 400, 50)], ids=["tavily", "brave"])
@pytest.mark.parametrize("query", ["całka " * 4000, "x" * 20_000, "wielowyrazowe " * 40], ids=["words", "one word", "chars"])
def test_long_query_is_cut_to_what_the_provider_accepts(factory, chars, words, query):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.params.get("q") or json.loads(request.content)["query"])
        return httpx.Response(200, json={})

    factory(handler).search(query)
    assert 0 < len(sent[0]) <= chars and len(sent[0].split()) <= words
    assert query.startswith(sent[0])


def test_adapter_zero_limit_makes_no_request():
    calls = []
    adapter = _adapter(lambda request: calls.append(request) or httpx.Response(500))
    assert adapter.search("s", "residua", limit=0) == []
    assert calls == []


# --- factories ---------------------------------------------------------------


def _settings(**overrides) -> Settings:
    base = {"data_dir": "/tmp/opencode/aasd-tool-layer-tests"}
    base.update(overrides)
    return Settings(**base)


def test_factory_falls_back_to_the_static_catalog_without_a_provider():
    assert isinstance(make_material_search(_settings()), StaticCatalogSearch)
    assert make_web_search(_settings()) is None
    assert isinstance(make_material_search(_settings(search_provider="none")), StaticCatalogSearch)


def test_factory_falls_back_to_the_static_catalog_without_an_api_key():
    assert isinstance(make_material_search(_settings(search_provider="tavily")), StaticCatalogSearch)
    assert isinstance(make_material_search(_settings(search_provider="brave")), StaticCatalogSearch)
    assert make_web_search(_settings(search_provider="tavily")) is None


@pytest.mark.parametrize(
    ("provider", "field", "client_class"),
    [("tavily", "tavily_api_key", TavilySearch), ("brave", "brave_api_key", BraveSearch)],
)
def test_factory_uses_the_web_search_when_provider_and_key_are_set(provider, field, client_class):
    search = make_material_search(_settings(search_provider=provider, **{field: "secret"}))
    assert isinstance(search, WebMaterialSearch)
    assert isinstance(search.web_search, client_class)
    assert isinstance(make_web_search(_settings(search_provider=provider, **{field: "secret"})), client_class)
    search.close()


def test_printed_settings_do_not_show_the_keys():
    names = ("api_key", "tavily_api_key", "brave_api_key", "embeddings_api_key")
    settings = Settings(**{name: f"secret-{name}" for name in names})
    assert settings.tavily_api_key == "secret-tavily_api_key"
    assert "secret" not in repr(settings)


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "Brave")
    monkeypatch.setenv("BRAVE_API_KEY", "k")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)  # the developer may have one
    monkeypatch.setenv("SEARCH_TIMEOUT", "7")
    monkeypatch.setenv("CHUNK_MAX_CHARS", "900")
    monkeypatch.setenv("CHUNK_OVERLAP", "100")
    settings = Settings.from_env()
    assert settings.search_provider == "brave"
    assert settings.brave_api_key == "k" and settings.tavily_api_key is None
    assert settings.search_timeout == 7
    assert (settings.chunk_max_chars, settings.chunk_overlap) == (900, 100)
    search = make_material_search(settings)
    assert isinstance(search.web_search, BraveSearch) and search.max_chars == 900 and search.overlap == 100
    search.close()


def test_unknown_provider_and_bad_overlap_are_rejected(monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "google")
    with pytest.raises(ValueError, match="SEARCH_PROVIDER"):
        Settings.from_env()
    monkeypatch.setenv("SEARCH_PROVIDER", "none")
    monkeypatch.setenv("CHUNK_MAX_CHARS", "100")
    monkeypatch.setenv("CHUNK_OVERLAP", "100")
    with pytest.raises(ValueError, match="CHUNK_OVERLAP"):
        Settings.from_env()
