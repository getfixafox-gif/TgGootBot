from __future__ import annotations

import random
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

KIND_LABELS = {
    "sticker": "[стикер]",
    "photo": "[фото]",
    "video": "[видео]",
    "voice": "[голосовое]",
    "audio": "[аудио]",
    "document": "[файл]",
    "animation": "[гифка]",
    "video_note": "[кружок]",
    "poll": "[опрос]",
    "location": "[геолокация]",
    "contact": "[контакт]",
    "dice": "[кубик]",
}

MAX_MESSAGE_CHARS = 450
MERGE_GAP_SECONDS = 90


@dataclass(slots=True)
class Participant:
    user_id: int | None
    name: str
    count: int = 0
    chars: int = 0
    replies_got: int = 0
    night: int = 0
    first_ts: int = 0
    last_ts: int = 0
    longest: int = 0


@dataclass(slots=True)
class ChatStats:
    total: int = 0
    participants: list[Participant] = field(default_factory=list)

    @property
    def users(self) -> int:
        return len(self.participants)


def _name(row: sqlite3.Row) -> str:
    name = (row["display_name"] or row["username"] or "безымянный").strip()
    name = re.sub(r"\s+", " ", name)
    return name[:32] or "безымянный"


def _body(row: sqlite3.Row) -> str:
    text = (row["text"] or "").strip()
    text = re.sub(r"[ \t]+", " ", text)
    if not text:
        return KIND_LABELS.get(row["kind"] or "text", "")
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[:MAX_MESSAGE_CHARS].rstrip() + "…"
    return text.replace("\n", " / ")


def fmt_dt(ts: int, tz: ZoneInfo, *, seconds: bool = False) -> str:
    dt = datetime.fromtimestamp(ts, tz)
    return dt.strftime("%d.%m %H:%M:%S" if seconds else "%d.%m %H:%M")


def fmt_clock(ts: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def period_label(rows: list[sqlite3.Row], tz: ZoneInfo) -> str:
    if not rows:
        return "пустота"
    return f"{fmt_dt(rows[0]['ts'], tz)} — {fmt_dt(rows[-1]['ts'], tz)}"


def build_transcript(
    rows: list[sqlite3.Row],
    tz: ZoneInfo,
    *,
    max_chars: int = 14000,
) -> tuple[str, bool]:
    """Собирает стенограмму, склеивая подряд идущие сообщения одного автора."""
    lines: list[str] = []
    prev_user: int | None | object = object()
    prev_ts = 0
    buffer: list[str] = []
    buffer_prefix = ""

    def flush() -> None:
        nonlocal buffer
        if buffer:
            lines.append(buffer_prefix + " / ".join(buffer))
            buffer = []

    for row in rows:
        body = _body(row)
        if not body:
            continue
        user_key = row["user_id"] if row["user_id"] is not None else row["display_name"]
        is_reply = bool(row["reply_to_name"]) and row["reply_to_user_id"] != row["user_id"]
        if (
            not is_reply
            and user_key == prev_user
            and row["ts"] - prev_ts <= MERGE_GAP_SECONDS
            and "→" not in buffer_prefix
        ):
            buffer.append(body)
        else:
            flush()
            name = _name(row)
            reply = ""
            if is_reply:
                target = (row["reply_to_name"] or "").strip()[:24]
                reply = f" →{target}"
            buffer_prefix = f"{fmt_clock(row['ts'], tz)} {name}{reply}: "
            buffer = [body]
        prev_user = user_key
        prev_ts = row["ts"]
    flush()

    truncated = False
    total = sum(len(x) + 1 for x in lines)
    if total > max_chars:
        truncated = True
        kept: list[str] = []
        budget = max_chars
        for line in reversed(lines):
            if len(line) + 1 > budget:
                break
            kept.append(line)
            budget -= len(line) + 1
        kept.reverse()
        lines = kept

    text = "\n".join(lines)
    if truncated:
        text = "…(самое начало переписки опущено, чтобы влезло в контекст)…\n" + text
    return text, truncated


def build_stats(rows: list[sqlite3.Row], tz: ZoneInfo) -> ChatStats:
    stats = ChatStats(total=len(rows))
    people: dict[object, Participant] = {}
    reply_counter: dict[object, int] = defaultdict(int)

    for row in rows:
        key = row["user_id"] if row["user_id"] is not None else row["display_name"]
        p = people.get(key)
        if p is None:
            p = Participant(user_id=row["user_id"], name=_name(row))
            people[key] = p
        p.count += 1
        p.chars += len(row["text"] or "")
        p.first_ts = p.first_ts or row["ts"]
        p.last_ts = row["ts"]
        p.longest = max(p.longest, len(row["text"] or ""))
        if datetime.fromtimestamp(row["ts"], tz).hour in (1, 2, 3, 4, 5):
            p.night += 1
        if row["reply_to_user_id"] is not None:
            reply_counter[row["reply_to_user_id"]] += 1

    for p in people.values():
        if p.user_id is not None:
            p.replies_got = reply_counter.get(p.user_id, 0)
    stats.participants = sorted(people.values(), key=lambda x: x.count, reverse=True)
    return stats


def format_stats(stats: ChatStats, tz: ZoneInfo, rows: list[sqlite3.Row]) -> str:
    if not stats.participants:
        return "Тут пока ни одного сообщения. Мне не из чего лепить шедевр."

    medals = ["🥇", "🥈", "🥉"]
    out = [
        "<b>📊 Хроники за период</b>",
        f"{period_label(rows, tz)} · сообщений: <b>{stats.total}</b> · участников: <b>{stats.users}</b>",
        "",
    ]
    for i, p in enumerate(stats.participants[:12]):
        mark = medals[i] if i < len(medals) else f"{i + 1}."
        share = 100 * p.count / max(1, stats.total)
        avg = p.chars // max(1, p.count)
        out.append(
            f"{mark} <b>{escape(p.name)}</b> — {p.count} сообщ. ({share:.0f}%), "
            f"в среднем {avg} симв."
        )

    night_owl = max(stats.participants, key=lambda x: x.night)
    if night_owl.night:
        out.append("")
        out.append(
            f"🌙 Ночной сторож: <b>{escape(night_owl.name)}</b> — "
            f"{night_owl.night} сообщ. между часом и шестью утра."
        )

    loudest = max(stats.participants, key=lambda x: x.longest)
    out.append(
        f"📜 Самый длинный монолог: <b>{escape(loudest.name)}</b> — "
        f"{loudest.longest} символов без единой точки."
    )

    most_quoted = max(stats.participants, key=lambda x: x.replies_got)
    if most_quoted.replies_got:
        out.append(
            f"🎯 Чаще всех цитировали: <b>{escape(most_quoted.name)}</b> "
            f"({most_quoted.replies_got} ответов)."
        )
    return "\n".join(out)


def choose_drama(
    rows: list[sqlite3.Row],
    rng: random.Random,
) -> tuple[Participant | None, Participant | None]:
    stats = build_stats(rows, ZoneInfo("UTC"))
    if not stats.participants:
        return None, None

    candidates = [p for p in stats.participants if p.count >= 3] or stats.participants
    if len(candidates) == 1:
        return candidates[0], candidates[0]

    weights = [max(1, p.count) for p in candidates]
    fav = rng.choices(candidates, weights=weights, k=1)[0]
    rest = [p for p in candidates if p is not fav]
    weights = [max(1, p.count) for p in rest]
    hate = rng.choices(rest, weights=weights, k=1)[0]
    return fav, hate


def escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


_HTML_TAG_RE = re.compile(r"<[^>]{1,80}>")


def sanitize_names(transcript: str) -> str:
    """Убираем то, что модель может случайно превратить в HTML-тег."""
    return _HTML_TAG_RE.sub("", transcript)
