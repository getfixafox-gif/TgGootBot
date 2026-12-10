SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    message_id      INTEGER NOT NULL,
    thread_id       INTEGER,
    user_id         INTEGER,
    username        TEXT,
    display_name    TEXT NOT NULL DEFAULT '',
    text            TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'text',
    reply_to_user_id INTEGER,
    reply_to_name   TEXT,
    ts              INTEGER NOT NULL,
    UNIQUE(chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_ts ON messages(chat_id, ts);
CREATE INDEX IF NOT EXISTS idx_messages_chat_user ON messages(chat_id, user_id);

CREATE TABLE IF NOT EXISTS chats (
    chat_id    INTEGER PRIMARY KEY,
    title      TEXT,
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    chat_id INTEGER NOT NULL DEFAULT 0,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (chat_id, key)
);

CREATE TABLE IF NOT EXISTS fics (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id  INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    model    TEXT,
    genre    TEXT,
    messages INTEGER DEFAULT 0,
    text     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fics_chat ON fics(chat_id, created_at);
"""
