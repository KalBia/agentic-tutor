"""External material search (Researcher tool).

Report B §10.2 lists an internet search API for the Researcher. The bootstrap
ships :class:`StaticCatalogSearch`, a deterministic stand-in backed by JSON
files in ``agentic_tutor/data/catalog`` (in the spirit of ``OFFERS`` in the
demos). Swap it for a real implementation of :class:`MaterialSearch`.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Protocol

from agentic_tutor.ontology import Material, SourceType
from agentic_tutor.storage.knowledge_base import tokens


class MaterialSearch(Protocol):
    def search(self, subject: str, query: str, *, limit: int = 5) -> list[Material]: ...


class StaticCatalogSearch:
    def __init__(self, catalog_dir: Path | None = None):
        self._items: list[dict] = []
        if catalog_dir is None:
            files = [
                f
                for f in resources.files("agentic_tutor.data.catalog").iterdir()
                if f.name.endswith(".json")
            ]
        else:
            files = sorted(catalog_dir.glob("*.json"))
        for f in files:
            data = json.loads(f.read_text(encoding="utf-8"))
            for item in data["materials"]:
                self._items.append({**item, "subject": data["subject"]})

    def search(self, subject: str, query: str, *, limit: int = 5) -> list[Material]:
        q = tokens(query)
        scored = []
        for item in self._items:
            if item["subject"].lower() != subject.lower():
                continue
            text = tokens(item["title"] + " " + item["content"] + " " + " ".join(item["topics"]))
            score = len(q & text)
            if score:
                scored.append((score, item))
        scored.sort(key=lambda s: s[0], reverse=True)
        return [
            Material(
                id=item["id"],
                title=item["title"],
                content=item["content"],
                source=item["source"],
                source_type=SourceType.EXTERNAL,
                topics=item["topics"],
            )
            for _, item in scored[:limit]
        ]
