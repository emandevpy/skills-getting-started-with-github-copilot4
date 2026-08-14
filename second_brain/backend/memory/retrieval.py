"""Hybrydowe wyszukiwanie w pamięci: wektory (sens) + FTS5 (dokładne słowa).

Wyniki obu wyszukiwań łączymy metodą Reciprocal Rank Fusion – nie wymaga
kalibrowania skal (dystans kosinusowy vs bm25), a jest odporna na sytuację,
w której jedna z metod kompletnie nie trafia.
"""

from __future__ import annotations

import re
import sqlite3

from ..db import serialize_vector
from ..llm import LLMClient, Recalled

RRF_K = 60          # stała wygładzająca z oryginalnej pracy o RRF
CANDIDATES = 30     # ile wyników bierzemy z każdej metody przed fuzją

# lekka preferencja pamięci trwałej – zasady i fakty ważą więcej niż pojedyncza
# wypowiedź sprzed miesiąca
KIND_WEIGHTS = {"procedural": 1.15, "semantic": 1.1, "episodic": 1.0}


def _fts_query(text: str) -> str:
    """Zamienia zdanie użytkownika na bezpieczne zapytanie FTS5 (tokeny OR)."""
    tokens = [t for t in re.findall(r"\w+", text.lower(), flags=re.UNICODE) if len(t) > 2]
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:20])


def _vector_hits(conn: sqlite3.Connection, client: LLMClient, query: str, limit: int) -> list[int]:
    vector = client.embed([query])[0]
    rows = conn.execute(
        "SELECT rowid FROM memory_vec WHERE embedding MATCH ? AND k = ? ORDER BY distance",
        (serialize_vector(vector), limit),
    ).fetchall()
    return [row["rowid"] for row in rows]


def _fts_hits(conn: sqlite3.Connection, query: str, limit: int) -> list[int]:
    match = _fts_query(query)
    if not match:
        return []
    rows = conn.execute(
        "SELECT rowid FROM memory_fts WHERE memory_fts MATCH ? ORDER BY bm25(memory_fts) LIMIT ?",
        (match, limit),
    ).fetchall()
    return [row["rowid"] for row in rows]


def search(conn: sqlite3.Connection, client: LLMClient, query: str, top_k: int = 8,
           kinds: tuple[str, ...] | None = None,
           exclude_refs: set[tuple[str, int]] | None = None) -> list[Recalled]:
    query = (query or "").strip()
    if not query:
        return []

    ranked: dict[int, float] = {}
    for hits in (_vector_hits(conn, client, query, CANDIDATES), _fts_hits(conn, query, CANDIDATES)):
        for rank, item_id in enumerate(hits):
            ranked[item_id] = ranked.get(item_id, 0.0) + 1.0 / (RRF_K + rank + 1)

    if not ranked:
        return []

    placeholders = ",".join("?" * len(ranked))
    rows = conn.execute(
        f"SELECT id, kind, ref_table, ref_id, text FROM memory_items WHERE id IN ({placeholders})",
        tuple(ranked),
    ).fetchall()

    exclude_refs = exclude_refs or set()
    results: list[Recalled] = []
    for row in rows:
        if kinds and row["kind"] not in kinds:
            continue
        if (row["ref_table"], row["ref_id"]) in exclude_refs:
            continue
        score = ranked[row["id"]] * KIND_WEIGHTS.get(row["kind"], 1.0)
        results.append(
            Recalled(kind=row["kind"], text=row["text"], score=score,
                     ref_id=row["ref_id"], ref_table=row["ref_table"])
        )

    results.sort(key=lambda r: r.score, reverse=True)
    return results[:top_k]


def item_ids_for(conn: sqlite3.Connection, recalled: list[Recalled]) -> list[int]:
    ids = []
    for item in recalled:
        row = conn.execute(
            "SELECT id FROM memory_items WHERE ref_table = ? AND ref_id = ?",
            (item.ref_table, item.ref_id),
        ).fetchone()
        if row:
            ids.append(row["id"])
    return ids
