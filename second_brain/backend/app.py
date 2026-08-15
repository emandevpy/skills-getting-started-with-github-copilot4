"""API HTTP dla aplikacji Second Brain.

Backend działa lokalnie (domyślnie 127.0.0.1:8765) i jest jedynym miejscem,
które dotyka bazy pamięci. Powłoka desktopowa (Electron) tylko go uruchamia
i wyświetla panele z katalogu ui/.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .assistant import Assistant
from .config import Config, load_config, save_config
from .llm import LLMError
from .memory import store

UI_DIR = Path(__file__).resolve().parent.parent / "ui"


class ChatRequest(BaseModel):
    message: str
    episode_id: int | None = None


class FactRequest(BaseModel):
    subject: str = "użytkownik"
    predicate: str
    object: str
    text: str | None = None
    confidence: float = 0.9


class ProcedureRequest(BaseModel):
    name: str
    text: str
    kind: str = "rule"
    trigger: str = ""
    steps: list[str] = Field(default_factory=list)


class QuestionRequest(BaseModel):
    question: str
    reason: str = ""


class AnswerRequest(BaseModel):
    answer: str


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    app = FastAPI(title="Second Brain", version="0.1.0")
    app.state.assistant = Assistant(cfg)

    def assistant() -> Assistant:
        return app.state.assistant

    # ------------------------------------------------------------- system
    @app.get("/api/health")
    def health():
        agent = assistant()
        return {
            "status": "ok",
            "provider": agent.cfg.provider,
            "chat_model": agent.cfg.chat_model,
            "needs_reindex": agent.needs_reindex(),
            "stats": store.stats(agent.conn),
        }

    @app.get("/api/config")
    def get_config():
        return assistant().cfg.public_dict()

    @app.put("/api/config")
    def put_config(updates: dict = Body(...)):
        agent = assistant()
        new_cfg = save_config(agent.cfg, updates)
        agent.apply_config(new_cfg)
        return new_cfg.public_dict()

    @app.get("/api/provider/status")
    def provider_status():
        return assistant().client.status()

    @app.post("/api/reindex")
    def reindex():
        return {"reindexed": assistant().reindex()}

    @app.post("/api/embed-dim/detect")
    def detect_embed_dim():
        """Pyta model embeddingów o wymiar wektora, zapisuje go i przebudowuje indeks."""
        agent = assistant()
        try:
            dim = agent.client.probe_embed_dim()
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        if dim == agent.cfg.embed_dim:
            return {"embed_dim": dim, "changed": False, "reindexed": 0}

        new_cfg = save_config(agent.cfg, {"embed_dim": dim})
        agent.apply_config(new_cfg)
        return {"embed_dim": dim, "changed": True, "reindexed": agent.reindex()}

    # --------------------------------------------------------------- czat
    @app.post("/api/chat")
    def chat(request: ChatRequest):
        try:
            return assistant().chat(request.message, request.episode_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/search")
    def search(q: str, top_k: int = 10, kind: str | None = None):
        kinds = tuple(kind.split(",")) if kind else None
        return {"results": assistant().search(q, top_k=top_k, kinds=kinds)}

    # --------------------------------------------------- pamięć epizodyczna
    @app.get("/api/episodes")
    def episodes(limit: int = 50):
        agent = assistant()
        return {"episodes": [dict(row) for row in store.list_episodes(agent.conn, limit)]}

    @app.get("/api/episodes/{episode_id}")
    def episode(episode_id: int):
        agent = assistant()
        row = agent.conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Nie ma takiego epizodu")
        messages = store.episode_messages(agent.conn, episode_id)
        return {"episode": dict(row), "messages": [dict(m) for m in messages]}

    @app.post("/api/episodes/{episode_id}/close")
    def close_episode(episode_id: int):
        return assistant().summarize_episode(episode_id)

    # --------------------------------------------------- pamięć semantyczna
    @app.get("/api/facts")
    def facts(status: str = "active"):
        agent = assistant()
        return {"facts": [dict(row) for row in store.list_facts(agent.conn, status)]}

    @app.post("/api/facts")
    def create_fact(request: FactRequest):
        agent = assistant()
        fact_id = store.upsert_fact(
            agent.conn, agent.client, request.subject, request.predicate, request.object,
            text=request.text, confidence=request.confidence,
        )
        return {"id": fact_id}

    @app.delete("/api/facts/{fact_id}")
    def remove_fact(fact_id: int):
        agent = assistant()
        store.delete_fact(agent.conn, fact_id)
        return {"deleted": fact_id}

    # -------------------------------------------------- pamięć proceduralna
    @app.get("/api/procedures")
    def procedures():
        agent = assistant()
        rows = []
        for row in store.list_procedures(agent.conn):
            item = dict(row)
            item["steps"] = json.loads(item["steps"] or "[]")
            rows.append(item)
        return {"procedures": rows}

    @app.post("/api/procedures")
    def create_procedure(request: ProcedureRequest):
        agent = assistant()
        proc_id = store.upsert_procedure(
            agent.conn, agent.client, request.name, request.text,
            kind=request.kind, trigger=request.trigger, steps=request.steps,
        )
        return {"id": proc_id}

    @app.delete("/api/procedures/{proc_id}")
    def remove_procedure(proc_id: int):
        agent = assistant()
        store.delete_procedure(agent.conn, proc_id)
        return {"deleted": proc_id}

    # ------------------------------------------------------ luki w wiedzy
    @app.get("/api/questions")
    def questions(status: str | None = None):
        agent = assistant()
        return {"questions": [dict(row) for row in store.list_questions(agent.conn, status)]}

    @app.post("/api/questions")
    def create_question(request: QuestionRequest):
        agent = assistant()
        return {"id": store.add_question(agent.conn, request.question, request.reason)}

    @app.post("/api/questions/{question_id}/answer")
    def answer(question_id: int, request: AnswerRequest):
        agent = assistant()
        store.answer_question(agent.conn, question_id, request.answer)
        return {"answered": question_id}

    @app.post("/api/questions/{question_id}/dismiss")
    def dismiss(question_id: int):
        agent = assistant()
        store.dismiss_question(agent.conn, question_id)
        return {"dismissed": question_id}

    # ----------------------------------------------------------------- UI
    if UI_DIR.exists():
        app.mount("/static", StaticFiles(directory=UI_DIR), name="static")

        @app.get("/")
        def index():
            return FileResponse(UI_DIR / "index.html")

    return app


def main() -> None:
    import os

    import uvicorn

    cfg = load_config()
    host = os.environ.get("SECOND_BRAIN_HOST", cfg.host)
    port = int(os.environ.get("SECOND_BRAIN_PORT", cfg.port))
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
