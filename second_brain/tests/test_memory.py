"""Testy warstwy pamięci: zapis, indeks, wyszukiwanie hybrydowe, ekstrakcja."""

from __future__ import annotations

import pytest

from backend.config import Config
from backend.db import connect
from backend.llm import LLMClient
from backend.memory import extract, retrieval, store


@pytest.fixture()
def ctx(tmp_path):
    cfg = Config(provider="offline", home=tmp_path, embed_dim=256)
    conn = connect(tmp_path / "test.db", cfg.embed_dim)
    yield conn, LLMClient(cfg)
    conn.close()


def test_fact_is_deduplicated(ctx):
    conn, client = ctx
    first = store.upsert_fact(conn, client, "użytkownik", "lubi", "kawę")
    second = store.upsert_fact(conn, client, "użytkownik", "lubi", "kawę", confidence=0.9)

    assert first == second
    assert len(store.list_facts(conn)) == 1
    assert conn.execute("SELECT confidence FROM facts WHERE id = ?", (first,)).fetchone()[0] == 0.9


def test_single_valued_fact_supersedes_previous(ctx):
    conn, client = ctx
    store.upsert_fact(conn, client, "użytkownik", "mieszka w", "Krakowie")
    new_id = store.upsert_fact(conn, client, "użytkownik", "mieszka w", "Gdańsku")
    store.supersede_facts(conn, "użytkownik", "mieszka w", new_id)

    active = store.list_facts(conn)
    assert [row["object"] for row in active] == ["Gdańsku"]
    # nieaktualny fakt znika też z indeksu wyszukiwania
    assert not any("Krakowie" in r.text for r in retrieval.search(conn, client, "gdzie mieszkam", top_k=5))


def test_search_finds_across_memory_kinds(ctx):
    conn, client = ctx
    store.upsert_fact(conn, client, "użytkownik", "pracuje nad", "projektem Atlas")
    store.upsert_procedure(conn, client, "raporty", "Raporty zawsze wysyłaj w piątki", kind="rule")
    episode = store.open_episode(conn)
    store.add_message(conn, client, episode["id"], "user", "Wczoraj rozmawialiśmy o migracji bazy danych")

    kinds = {r.kind for r in retrieval.search(conn, client, "projekt Atlas raporty migracja", top_k=10)}
    assert kinds == {"semantic", "procedural", "episodic"}


def test_search_ranks_relevant_memory_first(ctx):
    conn, client = ctx
    store.upsert_fact(conn, client, "użytkownik", "ma na imię", "Emil")
    store.upsert_fact(conn, client, "użytkownik", "lubi", "żeglarstwo")

    top = retrieval.search(conn, client, "jak mam na imię", top_k=1)
    assert top and "Emil" in top[0].text


def test_heuristic_extraction_finds_facts_and_rules():
    payload = extract.heuristic_extract(
        "Mam na imię Emil, mieszkam w Gdańsku. Zawsze odpisuj mi po polsku."
    )
    facts = {(f["predicate"], f["object"]) for f in payload["facts"]}

    assert ("ma na imię", "Emil") in facts
    assert ("mieszka w", "Gdańsku") in facts
    assert any("zawsze" in p["text"].lower() for p in payload["procedures"])


def test_heuristic_extraction_stops_at_conjunction():
    payload = extract.heuristic_extract("Mieszkam w Gdańsku i pracuję jako programista.")
    facts = {(f["predicate"], f["object"]) for f in payload["facts"]}

    assert ("mieszka w", "Gdańsku") in facts
    assert ("pracuje jako", "programista") in facts


def test_extract_and_store_creates_core_question(ctx):
    conn, client = ctx
    created = extract.extract_and_store(conn, client, "Mam na imię Emil", "Miło mi!")

    assert any("Emil" in fact["text"] for fact in created["facts"])
    # imię już znamy, więc pytamy o kolejny brakujący element profilu
    assert created["questions"]
    assert "imię" not in created["questions"][0]["question"].lower()


def test_reindex_rebuilds_vectors(ctx):
    conn, client = ctx
    store.upsert_fact(conn, client, "użytkownik", "lubi", "kawę")
    conn.execute("DELETE FROM memory_vec")
    conn.commit()

    assert store.reindex_all(conn, client) == 1
    assert retrieval.search(conn, client, "kawa", top_k=3)
