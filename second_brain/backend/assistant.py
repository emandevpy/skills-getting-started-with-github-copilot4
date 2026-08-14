"""Orkiestracja jednej tury rozmowy.

Pętla pamięci (za każdym razem taka sama):
    zapis wypowiedzi  ->  przywołanie pamięci  ->  budowa promptu  ->  model
    ->  zapis odpowiedzi  ->  ekstrakcja nowej wiedzy  ->  konsolidacja epizodu
"""

from __future__ import annotations

import sqlite3

from .config import Config
from .db import clear_reindex_flag, connect, get_meta, needs_reindex, set_meta
from .llm import LLMClient, LLMError, Recalled
from .memory import extract, retrieval, store

PERSONA = """Jesteś osobistym asystentem („second brain") użytkownika.
Masz dostęp do trzech rodzajów pamięci: epizodycznej (co i kiedy zostało powiedziane),
semantycznej (trwałe fakty) i proceduralnej (zasady i preferencje użytkownika).

Zasady odpowiadania:
- Korzystaj z sekcji PAMIĘĆ jak z własnych wspomnień; gdy przywołujesz coś z przeszłości,
  powiedz krótko, skąd to wiesz („mówiłeś wcześniej, że...").
- Nigdy nie zmyślaj wspomnień. Jeśli w pamięci czegoś nie ma, powiedz wprost, że tego nie wiesz.
- Stosuj się do zasad z pamięci proceduralnej.
- Odpowiadaj zwięźle, w języku użytkownika."""

SUMMARY_PROMPT = """Podsumuj poniższą rozmowę w 2-4 zdaniach, tak aby za miesiąc dało się
przypomnieć sobie jej treść. Pierwsza linia: krótki tytuł (maks. 8 słów).
Kolejne linie: podsumowanie. Bez nagłówków i formatowania."""

LAST_QUESTION_KEY = "last_asked_question_id"


class Assistant:
    def __init__(self, cfg: Config, conn: sqlite3.Connection | None = None,
                 client: LLMClient | None = None):
        self.cfg = cfg
        self.conn = conn or connect(cfg.db_path, cfg.embed_dim)
        self.client = client or LLMClient(cfg)

    # --------------------------------------------------------------- runtime
    def apply_config(self, cfg: Config) -> None:
        """Podmienia konfigurację w locie (panel Ustawienia)."""
        dim_changed = cfg.embed_dim != self.cfg.embed_dim
        model_changed = cfg.embed_model != self.cfg.embed_model or cfg.provider != self.cfg.provider
        self.client.close()
        self.cfg = cfg
        self.client = LLMClient(cfg)
        if dim_changed:
            self.conn.close()
            self.conn = connect(cfg.db_path, cfg.embed_dim)
        elif model_changed:
            set_meta(self.conn, "needs_reindex", "1")
            self.conn.commit()

    def close(self) -> None:
        self.client.close()
        self.conn.close()

    def reindex(self) -> int:
        count = store.reindex_all(self.conn, self.client)
        clear_reindex_flag(self.conn)
        return count

    def needs_reindex(self) -> bool:
        return needs_reindex(self.conn)

    # ------------------------------------------------------------------ chat
    def chat(self, text: str, episode_id: int | None = None) -> dict:
        text = (text or "").strip()
        if not text:
            raise ValueError("Pusta wiadomość")

        episode = (
            self.conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
            if episode_id else store.open_episode(self.conn)
        )
        if episode is None:
            raise ValueError(f"Epizod {episode_id} nie istnieje")

        # 1. jeśli poprzednio zadaliśmy pytanie, ta wypowiedź jest na nie odpowiedzią
        self._close_pending_question(text)

        # 2. zapis wypowiedzi użytkownika (trafia też do indeksu epizodycznego)
        user_message = store.add_message(self.conn, self.client, episode["id"], "user", text)

        # 3. przywołanie pamięci – bez świeżo zapisanej wiadomości
        recalled = retrieval.search(
            self.conn, self.client, text, top_k=self.cfg.recall_top_k,
            exclude_refs={("messages", user_message["id"])},
        )

        # 4. pytanie o lukę w wiedzy (maks. jedno na turę)
        question = None
        if self.cfg.ask_questions:
            question = store.next_question(self.conn)
            if question is None:
                # świeża pamięć: dopytujemy o podstawy już przy pierwszej wypowiedzi
                for item in extract.missing_core_questions(
                    self.conn, self.cfg.max_questions_per_turn, current_text=text
                ):
                    store.add_question(self.conn, item["question"], item["reason"])
                question = store.next_question(self.conn)

        # 5. prompt + model
        messages = self._build_prompt(episode["id"], recalled, question, user_message["id"])
        try:
            reply = self.client.chat(messages)
        except LLMError as exc:
            # wypowiedź użytkownika została już zapisana – pamięć nie traci danych
            raise exc

        assistant_message = store.add_message(self.conn, self.client, episode["id"], "assistant", reply)

        # 6. konsekwencje: użycie pamięci, zadane pytanie, ekstrakcja wiedzy
        store.touch_items(self.conn, retrieval.item_ids_for(self.conn, recalled))
        store.mark_procedures_used(
            self.conn, [r.ref_id for r in recalled if r.ref_table == "procedures"]
        )
        if question is not None:
            store.mark_question_asked(self.conn, question["id"])
            set_meta(self.conn, LAST_QUESTION_KEY, str(question["id"]))
            self.conn.commit()

        learned = extract.extract_and_store(
            self.conn, self.client, text, reply, source_message_id=user_message["id"],
            max_questions=self.cfg.max_questions_per_turn,
        )

        # 7. konsolidacja: długi epizod zamykamy podsumowaniem i zaczynamy nowy
        episode_row = self.conn.execute(
            "SELECT * FROM episodes WHERE id = ?", (episode["id"],)
        ).fetchone()
        consolidated = False
        if episode_row["message_count"] >= self.cfg.summarize_after:
            self.summarize_episode(episode_row["id"])
            consolidated = True

        return {
            "episode_id": episode["id"],
            "reply": reply,
            "message_id": assistant_message["id"],
            "recalled": [
                {"kind": r.kind, "text": r.text, "score": round(r.score, 5),
                 "ref_table": r.ref_table, "ref_id": r.ref_id}
                for r in recalled
            ],
            "asked_question": dict(question) if question is not None else None,
            "learned": learned,
            "episode_consolidated": consolidated,
        }

    # -------------------------------------------------------------- podprogi
    def _close_pending_question(self, answer_text: str) -> None:
        raw_id = get_meta(self.conn, LAST_QUESTION_KEY)
        if not raw_id:
            return
        row = self.conn.execute(
            "SELECT * FROM open_questions WHERE id = ? AND status = 'asked'", (int(raw_id),)
        ).fetchone()
        if row:
            store.answer_question(self.conn, row["id"], answer_text)
        set_meta(self.conn, LAST_QUESTION_KEY, "")
        self.conn.commit()

    def _build_prompt(self, episode_id: int, recalled: list[Recalled],
                      question, current_message_id: int) -> list[dict]:
        blocks = [PERSONA]

        if recalled:
            lines = ["PAMIĘĆ (najtrafniejsze wspomnienia):"]
            lines += [f"- [{r.kind}] {r.text}" for r in recalled]
            blocks.append("\n".join(lines))
        else:
            blocks.append("PAMIĘĆ: brak trafień dla tego tematu.")

        if question is not None:
            blocks.append(
                "PYTANIE DO ZADANIA: " + question["question"] +
                "\n(Zadaj je naturalnie na końcu odpowiedzi, jednym zdaniem.)"
            )

        messages = [{"role": "system", "content": "\n\n".join(blocks)}]

        history = store.episode_messages(self.conn, episode_id, limit=self.cfg.history_turns)
        for row in history:
            if row["id"] == current_message_id:
                continue
            messages.append({"role": row["role"], "content": row["content"]})

        current = self.conn.execute(
            "SELECT content FROM messages WHERE id = ?", (current_message_id,)
        ).fetchone()
        messages.append({"role": "user", "content": current["content"]})
        return messages

    # ------------------------------------------------------------- epizody
    def summarize_episode(self, episode_id: int) -> dict:
        rows = store.episode_messages(self.conn, episode_id)
        if not rows:
            return {"title": "", "summary": ""}

        transcript = "\n".join(f"{r['role'].upper()}: {r['content']}" for r in rows)
        title, summary = "", ""
        if not self.client.offline:
            try:
                raw = self.client.chat(
                    [{"role": "system", "content": SUMMARY_PROMPT},
                     {"role": "user", "content": transcript[:12000]}],
                    temperature=0.0,
                )
                lines = [line.strip() for line in raw.strip().splitlines() if line.strip()]
                if lines:
                    title, summary = lines[0][:120], " ".join(lines[1:]) or lines[0]
            except LLMError:
                pass

        if not summary:  # tryb offline / błąd modelu – podsumowanie zastępcze
            user_lines = [r["content"] for r in rows if r["role"] == "user"]
            title = (user_lines[0] if user_lines else rows[0]["content"])[:60]
            summary = " | ".join(user_lines)[:600]

        store.close_episode(self.conn, self.client, episode_id, title, summary)
        return {"title": title, "summary": summary}

    # ----------------------------------------------------------- wyszukiwanie
    def search(self, query: str, top_k: int = 10, kinds: tuple[str, ...] | None = None) -> list[dict]:
        results = retrieval.search(self.conn, self.client, query, top_k=top_k, kinds=kinds)
        return [
            {"kind": r.kind, "text": r.text, "score": round(r.score, 5),
             "ref_table": r.ref_table, "ref_id": r.ref_id}
            for r in results
        ]
