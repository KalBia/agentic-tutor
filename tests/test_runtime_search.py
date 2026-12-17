"""The session runtime picks the material search from the settings."""

from agentic_tutor.config import Settings
from agentic_tutor.runtime import build_session_agents
from agentic_tutor.tools.search import StaticCatalogSearch
from agentic_tutor.tools.web_search import WebMaterialSearch


def _search_of(settings: Settings):
    return build_session_agents("t-search", "Analiza zespolona", settings=settings).researcher.search


def test_default_runtime_uses_the_static_catalog(settings: Settings):
    assert isinstance(_search_of(settings), StaticCatalogSearch)


def test_configured_provider_switches_the_runtime_to_web_search(settings: Settings):
    configured = Settings(
        data_dir=settings.data_dir,
        search_provider="tavily",
        tavily_api_key="test-key",
    )
    assert isinstance(_search_of(configured), WebMaterialSearch)
