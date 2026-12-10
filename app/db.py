from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

import aiosqlite

from .schema import SCHEMA


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()
        await self._migrate()

    async def _migrate(self) -> None:
        """Дотягивает старую базу до текущей схемы, ничего не теряя."""
        async with self.conn.execute("PRAGMA table_info(messages)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        if "thread_id" not in columns:
            await self.conn.execute("ALTER TABLE messages ADD COLUMN thread_id INTEGER")
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_chat_thread_ts "
            "ON messages(chat_id, thread_id, ts)"
        )
        await self.conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    # ---------------------------------------------------------------- messages

    async def add_message(
        self,
        *,
        chat_id: int,
        message_id: int,
        thread_id: int | None = None,
        user_id: int | None,
        username: str | None,
        display_name: str,
        text: str,
        kind: str,
        reply_to_user_id: int | None,
        reply_to_name: str | None,
        ts: int,
    ) -> None:
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO messages
                    (chat_id, message_id, thread_id, user_id, username, display_name,
                     text, kind, reply_to_user_id, reply_to_name, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO UPDATE SET
                    text = excluded.text,
                    kind = excluded.kind,
                    username = excluded.username,
                    display_name = excluded.display_name,
                    thread_id = excluded.thread_id
                """,
                (
                    chat_id,
                    message_id,
                    thread_id,
                    user_id,
                    username,
                    display_name,
                    text,
                    kind,
                    reply_to_user_id,
                    reply_to_name,
                    ts,
                ),
            )
            await self.conn.execute(
                """
                INSERT INTO chats (chat_id, title, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = COALESCE(excluded.title, chats.title),
                    updated_at = excluded.updated_at
                """,
                (chat_id, None, int(time.time())),
            )
            await self.conn.commit()

    async def touch_chat(self, chat_id: int, title: str | None) -> None:
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO chats (chat_id, title, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = COALESCE(excluded.title, chats.title),
                    updated_at = excluded.updated_at
                """,
                (chat_id, title, int(time.time())),
            )
            await self.conn.commit()

    async def fetch(
        self,
        chat_id: int,
        *,
        limit: int | None = None,
        since_ts: int | None = None,
    ) -> list[sqlite3.Row]:
        where = ["chat_id = ?"]
        params: list[Any] = [chat_id]
        if since_ts is not None:
            where.append("ts >= ?")
            params.append(since_ts)

        if limit is not None:
            sql = (
                "SELECT * FROM ("
                "  SELECT * FROM messages WHERE "
                + " AND ".join(where)
                + " ORDER BY ts DESC, id DESC LIMIT ?"
                ") ORDER BY ts ASC, id ASC"
            )
            params.append(limit)
        else:
            sql = (
                "SELECT * FROM messages WHERE "
                + " AND ".join(where)
                + " ORDER BY ts ASC, id ASC"
            )
        async with self.conn.execute(sql, params) as cur:
            return list(await cur.fetchall())

    async def count(self, chat_id: int, *, since_ts: int | None = None) -> int:
        sql = "SELECT COUNT(*) FROM messages WHERE chat_id = ?"
        params: list[Any] = [chat_id]
        if since_ts is not None:
            sql += " AND ts >= ?"
            params.append(since_ts)
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def fetch_user(
        self, chat_id: int, user_id: int, *, limit: int = 400
    ) -> list[sqlite3.Row]:
        async with self.conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM messages
                WHERE chat_id = ? AND user_id = ?
                ORDER BY ts DESC, id DESC LIMIT ?
            ) ORDER BY ts ASC, id ASC
            """,
            (chat_id, user_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    async def search_user(self, chat_id: int, token: str) -> tuple[int, str] | None:
        token = token.strip().lstrip("@").lower()
        if not token:
            return None
        async with self.conn.execute(
            """
            SELECT user_id, display_name, username, COUNT(*) AS c
            FROM messages
            WHERE chat_id = ?
              AND (lower(username) = ? OR lower(username) LIKE ? OR lower(display_name) LIKE ?)
            GROUP BY user_id
            ORDER BY (lower(username) = ?) DESC, c DESC
            LIMIT 1
            """,
            (chat_id, token, f"%{token}%", f"%{token}%", token),
        ) as cur:
            row = await cur.fetchone()
        if not row or row["user_id"] is None:
            return None
        return int(row["user_id"]), (row["display_name"] or row["username"] or token)

    async def user_message_count(self, chat_id: int, user_id: int) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) FROM messages WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    # ---------------------------------------------------------------- settings

    async def get_setting(self, chat_id: int, key: str, default: str | None = None) -> str | None:
        async with self.conn.execute(
            "SELECT value FROM settings WHERE chat_id = ? AND key = ?",
            (chat_id, key),
        ) as cur:
            row = await cur.fetchone()
        return row["value"] if row else default

    async def set_setting(self, chat_id: int, key: str, value: str) -> None:
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO settings (chat_id, key, value) VALUES (?, ?, ?)
                ON CONFLICT(chat_id, key) DO UPDATE SET value = excluded.value
                """,
                (chat_id, key, value),
            )
            await self.conn.commit()

    async def delete_setting(self, chat_id: int, key: str) -> None:
        async with self._write_lock:
            await self.conn.execute(
                "DELETE FROM settings WHERE chat_id = ? AND key = ?", (chat_id, key)
            )
            await self.conn.commit()

    # -------------------------------------------------------------------- fics

    async def save_fic(
        self,
        *,
        chat_id: int,
        model: str,
        genre: str,
        messages: int,
        text: str,
    ) -> int:
        async with self._write_lock:
            cur = await self.conn.execute(
                """
                INSERT INTO fics (chat_id, created_at, model, genre, messages, text)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chat_id, int(time.time()), model, genre, messages, text),
            )
            await self.conn.commit()
            return int(cur.lastrowid or 0)

    async def last_fics(self, chat_id: int, limit: int = 1) -> list[sqlite3.Row]:
        async with self.conn.execute(
            "SELECT * FROM fics WHERE chat_id = ? ORDER BY created_at DESC LIMIT ?",
            (chat_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    # ------------------------------------------------------------------- misc

    async def known_chats(self) -> list[sqlite3.Row]:
        async with self.conn.execute(
            "SELECT * FROM chats ORDER BY updated_at DESC"
        ) as cur:
            return list(await cur.fetchall())


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def placeholders(items: Sequence[Any]) -> str:
    return ",".join("?" for _ in items)
