"""Testy end-to-end API – pełna pętla pamięci w trybie offline (bez modelu)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Config


@pytest.fixture()
def client(tmp_path):
    cfg = Config(provider="offline", home=tmp_path, embed_dim=256, summarize_after=6)
    app = create_app(cfg)
    with TestClient(app) as test_client:
        yield test_client
    app.state.assistant.close()


def test_health_reports_stats(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["provider"] == "offline"
    assert body["stats"]["facts"] == 0


def test_assistant_remembers_across_turns(client):
    first = client.post("/api/chat", json={"message": "Mam na imię Emil i pracuję nad projektem Atlas."})
    assert first.status_code == 200
    episode_id = first.json()["episode_id"]

    facts = client.get("/api/facts").json()["facts"]
    assert any("Emil" in fact["text"] for fact in facts)

    # nowa tura: pytamy o to, co powiedzieliśmy wcześniej
    second = client.post("/api/chat", json={"message": "Nad czym ja właściwie pracuję?", "episode_id": episode_id})
    recalled = " ".join(item["text"] for item in second.json()["recalled"])
    assert "Atlas" in recalled


def test_procedural_memory_is_recalled(client):
    client.post("/api/chat", json={"message": "Zawsze odpowiadaj mi krótko, maksymalnie trzema zdaniami."})
    response = client.post("/api/chat", json={"message": "Jak mam odpowiadać na maile?"})

    recalled = response.json()["recalled"]
    assert any(item["kind"] == "procedural" for item in recalled)


def test_assistant_does_not_ask_about_what_was_just_said(client):
    body = client.post("/api/chat", json={"message": "Mam na imię Emil."}).json()

    assert body["asked_question"] is not None
    assert "zwracać" not in body["asked_question"]["question"]


def test_assistant_asks_question_when_it_lacks_knowledge(client):
    response = client.post("/api/chat", json={"message": "Cześć!"})
    body = response.json()

    assert body["asked_question"] is not None
    assert body["asked_question"]["question"] in body["reply"]

    # odpowiedź użytkownika zamyka pytanie
    client.post("/api/chat", json={"message": "Mów mi Emil.", "episode_id": body["episode_id"]})
    answered = [q for q in client.get("/api/questions").json()["questions"] if q["status"] == "answered"]
    assert answered


def test_long_conversation_is_consolidated_into_summary(client):
    episode_id = None
    for i in range(4):
        response = client.post("/api/chat", json={"message": f"Notatka numer {i} o migracji bazy.", "episode_id": episode_id})
        episode_id = response.json()["episode_id"]

    episode = client.get(f"/api/episodes/{episode_id}").json()["episode"]
    assert episode["ended_at"] is not None
    assert episode["summary"]

    # podsumowanie epizodu jest wyszukiwalne w pamięci
    results = client.get("/api/search", params={"q": "migracja bazy"}).json()["results"]
    assert any(item["ref_table"] == "episodes" for item in results)


def test_manual_memory_crud(client):
    fact_id = client.post("/api/facts", json={"predicate": "lubi", "object": "herbatę"}).json()["id"]
    proc_id = client.post("/api/procedures", json={"name": "poranek", "text": "Rano podsumuj kalendarz"}).json()["id"]

    assert client.get("/api/search", params={"q": "herbata"}).json()["results"]
    assert client.get("/api/procedures").json()["procedures"][0]["name"] == "poranek"

    client.delete(f"/api/facts/{fact_id}")
    client.delete(f"/api/procedures/{proc_id}")
    assert client.get("/api/facts").json()["facts"] == []
    assert client.get("/api/procedures").json()["procedures"] == []


def test_config_update_keeps_api_key_masked(client):
    response = client.put("/api/config", json={"provider": "proxy", "api_key": "sekret-123"})
    body = response.json()

    assert body["provider"] == "proxy"
    assert body["base_url"]  # preset uzupełniony automatycznie
    assert body["api_key"] == "***" and body["has_api_key"] is True

    # ponowny zapis z maską nie kasuje klucza
    again = client.put("/api/config", json={"api_key": "***", "temperature": 0.1}).json()
    assert again["has_api_key"] is True and again["temperature"] == 0.1
