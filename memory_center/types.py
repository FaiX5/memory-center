"""Small dataclasses used across the Memory Center plugin."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Note:
    memory_id: str
    path: str
    type: str = "fact"
    title: str = ""
    status: str = "active"
    content_hash: str = ""
    body: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def trust(self) -> str:
        value = str(self.meta.get("trust", "active"))
        return value if value in {"active", "archive", "untrusted", "manual", "proposed"} else "active"

    @property
    def is_archive(self) -> bool:
        return self.trust in {"archive", "untrusted"} or self.status == "archived"


@dataclass
class SearchHit:
    source: str
    path: str
    score: float
    mode: str
    trust: str
    snippet: str
    memory_id: str = ""
    rag_row_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "path": self.path,
            "score": self.score,
            "mode": self.mode,
            "trust": self.trust,
            "snippet": self.snippet,
            "memory_id": self.memory_id,
            "rag_row_id": self.rag_row_id,
        }


@dataclass
class SearchResult:
    query: str
    results: list[SearchHit] = field(default_factory=list)
    mode: str = "lexical"
    total: int = 0
    as_of: float = 0.0
    degraded: bool = False
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "mode": self.mode,
            "total": self.total,
            "as_of": self.as_of,
            "degraded": self.degraded,
            "note": self.note,
            "results": [
                {
                    "source": h.source,
                    "path": h.path,
                    "score": round(h.score, 6),
                    "mode": h.mode,
                    "trust": h.trust,
                    "memory_id": h.memory_id,
                    "snippet": h.snippet,
                }
                for h in self.results
            ],
        }