-- Schemat pamięci Second Brain.
-- Trzy rodzaje pamięci mają własne tabele "źródłowe", ale wspólny indeks
-- wyszukiwania (memory_items + memory_fts + memory_vec), dzięki czemu jedno
-- zapytanie przeszukuje je wszystkie naraz.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------- EPIZODYCZNA
-- "co i kiedy się wydarzyło" – rozmowy podzielone na epizody
CREATE TABLE IF NOT EXISTS episodes (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL DEFAULT '',
    summary       TEXT NOT NULL DEFAULT '',
    started_at    TEXT NOT NULL,
    ended_at      TEXT,
    message_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY,
    episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_episode ON messages(episode_id, id);

-- ----------------------------------------------------------------- SEMANTYCZNA
-- "co jest prawdą" – trwałe fakty o użytkowniku i jego świecie
CREATE TABLE IF NOT EXISTS facts (
    id                INTEGER PRIMARY KEY,
    subject           TEXT NOT NULL,
    predicate         TEXT NOT NULL,
    object            TEXT NOT NULL,
    text              TEXT NOT NULL,
    confidence        REAL NOT NULL DEFAULT 0.6,
    source_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    status            TEXT NOT NULL DEFAULT 'active',  -- active | superseded | rejected
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS facts_triple
    ON facts(subject, predicate, object) WHERE status = 'active';

-- ----------------------------------------------------------------- PROCEDURALNA
-- "jak mam się zachowywać" – zasady, preferencje, powtarzalne procedury
CREATE TABLE IF NOT EXISTS procedures (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'rule',  -- rule | preference | workflow
    trigger      TEXT NOT NULL DEFAULT '',
    steps        TEXT NOT NULL DEFAULT '[]',    -- JSON: lista kroków
    text         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',
    usage_count  INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS procedures_name
    ON procedures(name) WHERE status = 'active';

-- --------------------------------------------------------------- LUKI W WIEDZY
-- pytania, które asystent ma zadać, gdy czegoś o nas nie wie
CREATE TABLE IF NOT EXISTS open_questions (
    id          INTEGER PRIMARY KEY,
    question    TEXT NOT NULL UNIQUE,
    reason      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open',  -- open | asked | answered | dismissed
    answer      TEXT,
    asked_count INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- ------------------------------------------------------------- INDEKS PAMIĘCI
CREATE TABLE IF NOT EXISTS memory_items (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,       -- episodic | semantic | procedural
    ref_table    TEXT NOT NULL,
    ref_id       INTEGER NOT NULL,
    text         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    use_count    INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS memory_items_ref ON memory_items(ref_table, ref_id);
CREATE INDEX IF NOT EXISTS memory_items_kind ON memory_items(kind, id);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, tokenize = 'unicode61');
