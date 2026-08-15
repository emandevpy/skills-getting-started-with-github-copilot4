"""Warstwa dostępu do SQLite + sqlite-vec.

Cała pamięć aplikacji mieści się w jednym pliku .db (łatwy backup, zero
infrastruktury). Wektory trzymamy w wirtualnej tabeli vec0, słowa kluczowe w FTS5.
"""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

import sqlite_vec

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def serialize_vector(vector: list[float]) -> bytes:
    """Format oczekiwany przez sqlite-vec (little-endian float32)."""
    return struct.pack(f"{len(vector)}f", *vector)


def connect(db_path: Path | str, embed_dim: int) -> sqlite3.Connection:
    db_path = Path(db_path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)

    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    _ensure_vector_table(conn, embed_dim)
    conn.commit()
    return conn


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def _ensure_vector_table(conn: sqlite3.Connection, embed_dim: int) -> None:
    """Wymiar wektora jest wpisany w definicję vec0, więc jego zmiana wymaga
    przebudowy tabeli. Trzymamy aktualny wymiar w `meta` i pilnujemy zgodności."""
    stored = get_meta(conn, "embed_dim")
    if stored is not None and int(stored) != embed_dim:
        conn.execute("DROP TABLE IF EXISTS memory_vec")
        stored = None

    if stored is None:
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS memory_vec USING vec0(embedding float[{embed_dim}])"
        )
        set_meta(conn, "embed_dim", str(embed_dim))
        # wektory nie pasują już do indeksu – oznacz do przebudowy
        if conn.execute("SELECT COUNT(*) AS c FROM memory_items").fetchone()["c"]:
            set_meta(conn, "needs_reindex", "1")


def needs_reindex(conn: sqlite3.Connection) -> bool:
    return get_meta(conn, "needs_reindex") == "1"


def clear_reindex_flag(conn: sqlite3.Connection) -> None:
    set_meta(conn, "needs_reindex", "0")
