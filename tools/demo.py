"""Быстрая проверка модели без Telegram.

Пишет фанфик по выдуманной переписке и печатает его в консоль.
Удобно подбирать модель и смотреть, насколько она смешная.

    python tools/demo.py
    python tools/demo.py --model qwen2.5:7b --genre noir --spice 2
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402
from app.ollama_client import Ollama, OllamaError  # noqa: E402
from app.prompts import (  # noqa: E402
    GENRE_BY_KEY,
    GENRES,
    build_fic_messages,
    build_roast_messages,
    pick_genre,
)
from app.transcript import Participant  # noqa: E402

FAKE_CHAT = """09:02 Вася: ну чё
09:03 Вася: я опять проспал, метро это зло
09:07 Маша: ты просыпаешься в 14:00, какое метро
09:08 Маша: у тебя будильник стоит на 13:50 и называется «пораньше»
09:10 Дима: а я вчера начал бегать
09:10 Дима: пробежал 200 метров и пошёл домой, потому что начался дождь
09:11 Кот: дождя не было
09:12 Дима: был
09:12 Дима: я его чувствовал
09:15 Маша: короче в пятницу собираемся у меня
09:16 Вася: я приду но опоздаю на два часа
09:17 Маша: ты всегда опаздываешь
09:18 Вася: это часть моего образа
09:22 Кот: я принесу настолку
09:23 Дима: только не ту скучную про поезда
09:24 Кот: она не скучная
09:24 Кот: там можно проиграть за 40 минут
09:30 Маша: Вася ты опять скинул стикер с жабой
09:31 Вася: это мой способ сказать что мне тревожно
09:33 Дима: а у меня тревожно от твоей жабы
09:40 Маша: всё, я устала, напишу в чат позже
09:41 Маша: (пишет через минуту) ну и ладно
09:55 Кот: кот скинул лапу на клавиатуру и чуть не удалил чат
09:56 Вася: кот у нас единственный кто работает
"""


async def main() -> int:
    settings = load_settings()
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=settings.model)
    parser.add_argument("--genre", choices=[g.key for g in GENRES], default=None)
    parser.add_argument("--spice", type=int, choices=(1, 2, 3), default=settings.spice)
    parser.add_argument("--roast", action="store_true", help="проверить режим досье")
    args = parser.parse_args()

    rng = random.Random()
    genre = GENRE_BY_KEY[args.genre] if args.genre else pick_genre(None, rng)
    participants = [
        Participant(1, "Вася"),
        Participant(2, "Маша"),
        Participant(3, "Дима"),
        Participant(4, "Кот"),
    ]
    fav = rng.choice(participants)
    hate = rng.choice([p for p in participants if p is not fav])

    messages = build_fic_messages(
        transcript=FAKE_CHAT.strip(),
        participants=participants,
        genre=genre,
        spice=args.spice,
        fav=fav,
        hate=hate,
        period="09:02 — 09:56 сегодня",
        total_messages=22,
        words=600,
        chapters=3,
    )
    if args.roast:
        messages = build_roast_messages(
            target="Вася",
            transcript=FAKE_CHAT.strip(),
            spice=args.spice,
            total_messages=22,
        )

    print(f"Модель: {args.model} · жанр: {genre.title} · тайная симпатия: {fav.name}\n")
    print("=" * 60)
    ollama = Ollama(settings.ollama_url, args.model)
    try:
        async for piece in ollama.chat_stream(messages, num_predict=1500):
            print(piece, end="", flush=True)
    except OllamaError as exc:
        print(f"\n[Ошибка] {exc}")
        return 1
    finally:
        await ollama.close()
    print("\n" + "=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
