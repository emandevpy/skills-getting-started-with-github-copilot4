"""Zapis i odczyt trzech rodzajów pamięci + wspólny indeks wyszukiwania."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from ..db import serialize_vector
from ..llm import LLMClient

KINDS = ("episodic", "semantic", "procedural")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- indeks
def index_item(conn: sqlite3.Connection, client: LLMClient, kind: str, ref_table: str,
               ref_id: int, text: str) -> int:
    """Dodaje (lub odświeża) wpis w indeksie: metadane + FTS + wektor."""
    text = (text or "").strip()
    conn.execute(
        """INSERT INTO memory_items(kind, ref_table, ref_id, text, created_at)
           VALUES(?, ?, ?, ?, ?)
           ON CONFLICT(ref_table, ref_id) DO UPDATE SET text = excluded.text, kind = excluded.kind""",
        (kind, ref_table, ref_id, text, now()),
    )
    row = conn.execute(
        "SELECT id FROM memory_items WHERE ref_table = ? AND ref_id = ?", (ref_table, ref_id)
    ).fetchone()
    item_id = row["id"]

    conn.execute("DELETE FROM memory_fts WHERE rowid = ?", (item_id,))
    conn.execute("INSERT INTO memory_fts(rowid, text) VALUES(?, ?)", (item_id, text))

    vector = client.embed([text])[0]
    conn.execute("DELETE FROM memory_vec WHERE rowid = ?", (item_id,))
    conn.execute(
        "INSERT INTO memory_vec(rowid, embedding) VALUES(?, ?)", (item_id, serialize_vector(vector))
    )
    conn.commit()
    return item_id


def unindex_item(conn: sqlite3.Connection, ref_table: str, ref_id: int) -> None:
    row = conn.execute(
        "SELECT id FROM memory_items WHERE ref_table = ? AND ref_id = ?", (ref_table, ref_id)
    ).fetchone()
    if not row:
        return
    item_id = row["id"]
    conn.execute("DELETE FROM memory_fts WHERE rowid = ?", (item_id,))
    conn.execute("DELETE FROM memory_vec WHERE rowid = ?", (item_id,))
    conn.execute("DELETE FROM memory_items WHERE id = ?", (item_id,))
    conn.commit()


def reindex_all(conn: sqlite3.Connection, client: LLMClient) -> int:
    """Przelicza wszystkie wektory – po zmianie modelu embeddingów."""
    rows = conn.execute("SELECT id, text FROM memory_items ORDER BY id").fetchall()
    conn.execute("DELETE FROM memory_vec")
    for row in rows:
        vector = client.embed([row["text"]])[0]
        conn.execute(
            "INSERT INTO memory_vec(rowid, embedding) VALUES(?, ?)",
            (row["id"], serialize_vector(vector)),
        )
    conn.commit()
    return len(rows)


def touch_items(conn: sqlite3.Connection, item_ids: list[int]) -> None:
    """Odnotowuje użycie wspomnienia – zasila ranking i panel statystyk."""
    if not item_ids:
        return
    placeholders = ",".join("?" * len(item_ids))
    conn.execute(
        f"UPDATE memory_items SET use_count = use_count + 1, last_used_at = ? WHERE id IN ({placeholders})",
        (now(), *item_ids),
    )
    conn.commit()


# ------------------------------------------------------------- epizodyczna
def open_episode(conn: sqlite3.Connection) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM episodes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row:
        return row
    cursor = conn.execute(
        "INSERT INTO episodes(title, started_at) VALUES(?, ?)", ("Nowa rozmowa", now())
    )
    conn.commit()
    return conn.execute("SELECT * FROM episodes WHERE id = ?", (cursor.lastrowid,)).fetchone()


def add_message(conn: sqlite3.Connection, client: LLMClient, episode_id: int, role: str,
                content: str) -> sqlite3.Row:
    cursor = conn.execute(
        "INSERT INTO messages(episode_id, role, content, created_at) VALUES(?, ?, ?, ?)",
        (episode_id, role, content, now()),
    )
    conn.execute(
        "UPDATE episodes SET message_count = message_count + 1 WHERE id = ?", (episode_id,)
    )
    conn.commit()
    message_id = cursor.lastrowid

    # do indeksu trafiają wypowiedzi użytkownika – to one niosą treść epizodu
    if role == "user":
        index_item(conn, client, "episodic", "messages", message_id, content)

    return conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()


def episode_messages(conn: sqlite3.Connection, episode_id: int, limit: int | None = None) -> list[sqlite3.Row]:
    if limit:
        rows = conn.execute(
            "SELECT * FROM messages WHERE episode_id = ? ORDER BY id DESC LIMIT ?",
            (episode_id, limit),
        ).fetchall()
        return list(reversed(rows))
    return conn.execute(
        "SELECT * FROM messages WHERE episode_id = ? ORDER BY id", (episode_id,)
    ).fetchall()


def close_episode(conn: sqlite3.Connection, client: LLMClient, episode_id: int,
                  title: str, summary: str) -> None:
    conn.execute(
        "UPDATE episodes SET ended_at = ?, title = ?, summary = ? WHERE id = ?",
        (now(), title, summary, episode_id),
    )
    conn.commit()
    if summary:
        index_item(conn, client, "episodic", "episodes", episode_id, f"{title}: {summary}")


def list_episodes(conn: sqlite3.Connection, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM episodes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# -------------------------------------------------------------- semantyczna
def upsert_fact(conn: sqlite3.Connection, client: LLMClient, subject: str, predicate: str,
                object_: str, text: str | None = None, confidence: float = 0.6,
                source_message_id: int | None = None) -> int:
    subject, predicate, object_ = subject.strip(), predicate.strip(), object_.strip()
    text = (text or f"{subject} {predicate} {object_}").strip()

    existing = conn.execute(
        "SELECT id FROM facts WHERE subject = ? AND predicate = ? AND object = ? AND status = 'active'",
        (subject, predicate, object_),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE facts SET confidence = MAX(confidence, ?), text = ?, updated_at = ? WHERE id = ?",
            (confidence, text, now(), existing["id"]),
        )
        conn.commit()
        index_item(conn, client, "semantic", "facts", existing["id"], text)
        return existing["id"]

    cursor = conn.execute(
        """INSERT INTO facts(subject, predicate, object, text, confidence, source_message_id,
                             created_at, updated_at)
           VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
        (subject, predicate, object_, text, confidence, source_message_id, now(), now()),
    )
    conn.commit()
    fact_id = cursor.lastrowid
    index_item(conn, client, "semantic", "facts", fact_id, text)
    return fact_id


def supersede_facts(conn: sqlite3.Connection, subject: str, predicate: str, keep_id: int) -> int:
    """Oznacza starsze fakty o tym samym (subject, predicate) jako nieaktualne.

    Używane dla predykatów jednowartościowych, np. "mieszka w"."""
    rows = conn.execute(
        """SELECT id FROM facts
           WHERE subject = ? AND predicate = ? AND status = 'active' AND id != ?""",
        (subject.strip(), predicate.strip(), keep_id),
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE facts SET status = 'superseded', updated_at = ? WHERE id = ?", (now(), row["id"])
        )
        unindex_item(conn, "facts", row["id"])
    conn.commit()
    return len(rows)


def list_facts(conn: sqlite3.Connection, status: str = "active", limit: int = 200) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM facts WHERE status = ? ORDER BY updated_at DESC LIMIT ?", (status, limit)
    ).fetchall()


def delete_fact(conn: sqlite3.Connection, fact_id: int) -> None:
    conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
    conn.commit()
    unindex_item(conn, "facts", fact_id)


# -------------------------------------------------------------- proceduralna
def upsert_procedure(conn: sqlite3.Connection, client: LLMClient, name: str, text: str,
                     kind: str = "rule", trigger: str = "", steps: list[str] | None = None) -> int:
    name = name.strip()
    steps_json = json.dumps(steps or [], ensure_ascii=False)
    indexed_text = " ".join(filter(None, [text.strip(), trigger.strip(), *(steps or [])]))

    existing = conn.execute(
        "SELECT id FROM procedures WHERE name = ? AND status = 'active'", (name,)
    ).fetchone()
    if existing:
        conn.execute(
            """UPDATE procedures SET text = ?, kind = ?, trigger = ?, steps = ?, updated_at = ?
               WHERE id = ?""",
            (text.strip(), kind, trigger.strip(), steps_json, now(), existing["id"]),
        )
        conn.commit()
        index_item(conn, client, "procedural", "procedures", existing["id"], indexed_text)
        return existing["id"]

    cursor = conn.execute(
        """INSERT INTO procedures(name, kind, trigger, steps, text, created_at, updated_at)
           VALUES(?, ?, ?, ?, ?, ?, ?)""",
        (name, kind, trigger.strip(), steps_json, text.strip(), now(), now()),
    )
    conn.commit()
    proc_id = cursor.lastrowid
    index_item(conn, client, "procedural", "procedures", proc_id, indexed_text)
    return proc_id


def list_procedures(conn: sqlite3.Connection, status: str = "active") -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM procedures WHERE status = ? ORDER BY updated_at DESC", (status,)
    ).fetchall()


def delete_procedure(conn: sqlite3.Connection, proc_id: int) -> None:
    conn.execute("DELETE FROM procedures WHERE id = ?", (proc_id,))
    conn.commit()
    unindex_item(conn, "procedures", proc_id)


def mark_procedures_used(conn: sqlite3.Connection, proc_ids: list[int]) -> None:
    for proc_id in proc_ids:
        conn.execute(
            "UPDATE procedures SET usage_count = usage_count + 1, last_used_at = ? WHERE id = ?",
            (now(), proc_id),
        )
    conn.commit()


# ------------------------------------------------------------ luki w wiedzy
def add_question(conn: sqlite3.Connection, question: str, reason: str = "") -> int | None:
    question = question.strip()
    if not question:
        return None
    existing = conn.execute(
        "SELECT id, status FROM open_questions WHERE question = ?", (question,)
    ).fetchone()
    if existing:
        return existing["id"]
    cursor = conn.execute(
        "INSERT INTO open_questions(question, reason, created_at, updated_at) VALUES(?, ?, ?, ?)",
        (question, reason, now(), now()),
    )
    conn.commit()
    return cursor.lastrowid


def next_question(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """Najstarsze niezadane pytanie; jeśli nie ma – najrzadziej zadawane."""
    return conn.execute(
        """SELECT * FROM open_questions WHERE status IN ('open', 'asked')
           ORDER BY asked_count ASC, id ASC LIMIT 1"""
    ).fetchone()


def mark_question_asked(conn: sqlite3.Connection, question_id: int) -> None:
    conn.execute(
        """UPDATE open_questions SET status = 'asked', asked_count = asked_count + 1, updated_at = ?
           WHERE id = ?""",
        (now(), question_id),
    )
    conn.commit()


def answer_question(conn: sqlite3.Connection, question_id: int, answer: str) -> None:
    conn.execute(
        "UPDATE open_questions SET status = 'answered', answer = ?, updated_at = ? WHERE id = ?",
        (answer, now(), question_id),
    )
    conn.commit()


def dismiss_question(conn: sqlite3.Connection, question_id: int) -> None:
    conn.execute(
        "UPDATE open_questions SET status = 'dismissed', updated_at = ? WHERE id = ?",
        (now(), question_id),
    )
    conn.commit()


def list_questions(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    if status:
        return conn.execute(
            "SELECT * FROM open_questions WHERE status = ? ORDER BY id DESC", (status,)
        ).fetchall()
    return conn.execute("SELECT * FROM open_questions ORDER BY id DESC").fetchall()


def stats(conn: sqlite3.Connection) -> dict:
    def count(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    return {
        "episodes": count("SELECT COUNT(*) FROM episodes"),
        "messages": count("SELECT COUNT(*) FROM messages"),
        "facts": count("SELECT COUNT(*) FROM facts WHERE status = 'active'"),
        "procedures": count("SELECT COUNT(*) FROM procedures WHERE status = 'active'"),
        "open_questions": count("SELECT COUNT(*) FROM open_questions WHERE status IN ('open','asked')"),
        "indexed": count("SELECT COUNT(*) FROM memory_items"),
    }
