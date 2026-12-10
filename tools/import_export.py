"""Импорт истории чата из JSON-экспорта Telegram Desktop.

Зачем: Telegram Bot API не отдаёт историю до момента добавления бота.
Если хочешь, чтобы первый фанфик был по всей переписке — экспортируй чат
в Telegram Desktop и залей сюда.

Пример:
    python tools/import_export.py --chat-id -1001234567890 --file result.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.schema import SCHEMA  # noqa: E402

MEDIA_KINDS = {
    "sticker": "sticker",
    "photo": "photo",
    "video_file": "video",
    "voice_message": "voice",
    "audio_file": "audio",
    "video_message": "video_note",
    "animation": "animation",
    "document": "document",
}


def extract_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text", "")))
        return "".join(parts)
    return ""


def parse_ts(msg: dict) -> int:
    raw = msg.get("date_unixtime")
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    date = msg.get("date")
    if date:
        try:
            return int(datetime.fromisoformat(date).timestamp())
        except ValueError:
            pass
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Импорт экспорта Telegram в базу бота")
    parser.add_argument("--chat-id", type=int, required=True, help="ID чата, куда импортировать (отрицательный для групп)")
    parser.add_argument("--file", type=Path, required=True, help="Путь к result.json из экспорта Telegram Desktop")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "bot.db")
    parser.add_argument("--reset", action="store_true", help="Сначала удалить уже сохранённые сообщения этого чата")
    args = parser.parse_args()

    if not args.file.exists():
        print(f"Файл не найден: {args.file}")
        return 1

    data = json.loads(args.file.read_text(encoding="utf-8"))
    messages = data.get("messages", [])
    print(f"В экспорте сообщений: {len(messages)}")

    args.db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(args.db)
    conn.executescript(SCHEMA)

    if args.reset:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (args.chat_id,))
        print("Старые сообщения этого чата удалены.")

    inserted = 0
    skipped = 0
    for msg in messages:
        if msg.get("type") != "message":
            skipped += 1
            continue

        from_id = str(msg.get("from_id") or "")
        if from_id.startswith("user"):
            user_id = int(from_id[4:])
        elif from_id.startswith("channel"):
            user_id = None
        else:
            skipped += 1
            continue

        text = extract_text(msg.get("text")).strip()
        kind = MEDIA_KINDS.get(msg.get("media_type", ""), "text")
        if not text and kind == "text":
            skipped += 1
            continue

        ts = parse_ts(msg)
        if not ts:
            skipped += 1
            continue

        reply_name = None
        reply_user_id = None

        conn.execute(
            """
            INSERT INTO messages
                (chat_id, message_id, user_id, username, display_name,
                 text, kind, reply_to_user_id, reply_to_name, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, message_id) DO UPDATE SET
                text = excluded.text,
                kind = excluded.kind,
                display_name = excluded.display_name
            """,
            (
                args.chat_id,
                int(msg.get("id", 0)),
                user_id,
                None,
                str(msg.get("from") or "безымянный")[:64],
                text,
                kind,
                reply_user_id,
                reply_name,
                ts,
            ),
        )
        inserted += 1
        if inserted % 1000 == 0:
            conn.commit()
            print(f"  … {inserted}")

    conn.execute(
        """
        INSERT INTO chats (chat_id, title, updated_at) VALUES (?, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at
        """,
        (args.chat_id, data.get("name"), int(datetime.now().timestamp())),
    )
    conn.commit()
    conn.close()

    print(f"Готово: загружено {inserted}, пропущено {skipped}.")
    print(f"База: {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
