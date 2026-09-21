"""Topic-scope SQLite index for normalized literature metadata."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Iterable, Protocol


class SearchPaperLike(Protocol):
    provider: str
    provider_record_id: str
    doi: str
    arxiv_id: str
    title: str
    abstract: str
    authors: list[str]
    year: int


class LiteratureIndex:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS papers (
                    provider TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    doi TEXT NOT NULL DEFAULT '',
                    arxiv_id TEXT NOT NULL DEFAULT '',
                    openalex_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    abstract TEXT NOT NULL,
                    authors_json TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY(provider, provider_id)
                );
                CREATE INDEX IF NOT EXISTS papers_doi ON papers(doi);
                CREATE INDEX IF NOT EXISTS papers_title ON papers(title);
                """
            )

    def upsert(self, papers: Iterable[SearchPaperLike]) -> None:
        now = time.time()
        with sqlite3.connect(self.path) as db:
            for paper in papers:
                payload = {
                    "provider": paper.provider,
                    "provider_record_id": paper.provider_record_id,
                    "doi": paper.doi,
                    "arxiv_id": paper.arxiv_id,
                    "title": paper.title,
                    "abstract": paper.abstract,
                    "authors": list(paper.authors),
                    "year": int(paper.year),
                }
                db.execute(
                    """
                    INSERT INTO papers(provider,provider_id,doi,arxiv_id,openalex_id,title,abstract,authors_json,year,payload_json,first_seen,last_seen)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(provider,provider_id) DO UPDATE SET
                      doi=excluded.doi, arxiv_id=excluded.arxiv_id,
                      title=excluded.title, abstract=excluded.abstract,
                      authors_json=excluded.authors_json, year=excluded.year,
                      payload_json=excluded.payload_json, last_seen=excluded.last_seen
                    """,
                    (
                        paper.provider,
                        paper.provider_record_id,
                        paper.doi,
                        paper.arxiv_id,
                        paper.provider_record_id if paper.provider == "openalex" else "",
                        paper.title,
                        paper.abstract,
                        json.dumps(list(paper.authors), ensure_ascii=True),
                        int(paper.year),
                        json.dumps(payload, ensure_ascii=True, sort_keys=True),
                        now,
                        now,
                    ),
                )

    def search(self, query: str, *, limit: int = 20) -> list[dict[str, object]]:
        terms = [term.casefold() for term in query.split() if term.strip()]
        if not terms:
            return []
        where = " AND ".join("(lower(title) LIKE ? OR lower(abstract) LIKE ?)" for _ in terms)
        args = [value for term in terms for value in (f"%{term}%", f"%{term}%")]
        with sqlite3.connect(self.path) as db:
            rows = db.execute(
                f"SELECT payload_json FROM papers WHERE {where} ORDER BY last_seen DESC LIMIT ?",
                (*args, int(limit)),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]
