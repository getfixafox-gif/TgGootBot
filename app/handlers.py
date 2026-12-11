from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    ChatMemberUpdated,
    CopyTextButton,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from . import prompts
from .ollama_client import OllamaError
from .render import StreamRenderer, keep_typing, md_to_tg_html
from .state import state
from .transcript import (
    build_stats,
    build_transcript,
    choose_drama,
    escape,
    format_stats,
    period_label,
)

log = logging.getLogger(__name__)

router = Router(name="commands")
logger_router = Router(name="logger")

_PERIOD_RE = re.compile(r"^(\d+)\s*([hdm])?$", re.IGNORECASE)


def _copy_board(items: list[tuple[str, str]], per_row: int = 3) -> InlineKeyboardMarkup:
    """Кнопки-ярлыки: нажал — команда в буфере обмена, ничего не отправляется."""
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(items), per_row):
        rows.append(
            [
                InlineKeyboardButton(text=label[:64], copy_text=CopyTextButton(text=cmd))
                for label, cmd in items[i : i + per_row]
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


HELP_BOARD = _copy_board(
    [
        ("/fic", "/fic"),
        ("/saga", "/saga"),
        ("/roast", "/roast"),
        ("/stats", "/stats"),
        ("/last", "/last"),
        ("/cancel", "/cancel"),
        ("/style", "/style"),
        ("/spice", "/spice"),
        ("/topic here", "/topic here"),
        ("/model", "/model"),
        ("/chatid", "/chatid"),
        ("/ping", "/ping"),
    ]
)

SPICE_BOARD = _copy_board(
    [
        ("🌶1 мягко", "/spice 1"),
        ("🌶2 жёстко", "/spice 2"),
        ("🌶3 ядерно", "/spice 3"),
    ]
)

TOPIC_BOARD = _copy_board([("/topic here", "/topic here"), ("/topic off", "/topic off")], 2)


def _style_board() -> InlineKeyboardMarkup:
    items = [(g.title, f"/style {g.key}") for g in prompts.GENRES]
    items.append(("🎲 случайно", "/style random"))
    return _copy_board(items, per_row=2)

HELP_TEXT = """<b>Шенсю — летописец вашего чата</b>
Он читает переписку и превращает её в злой абсурдный фанфик. Все получают по заслугам.
Работает в группах: добавь меня и отключи privacy mode в @BotFather.

<b>Основное</b>
/fic — фанфик по последним сообщениям
/fic 500 — по последним 500
/fic 6h — за последние 6 часов
/fic 2d — за последние 2 дня
/saga — большая сага с хроникой (для длинных периодов)
/last — последний опус
/cancel — остановить генерацию

<b>Разбор конкретного человека</b>
/roast — ответь на его сообщение и вызови
/roast @nickname — досье по нику

<b>Настройки чата</b>
/style — жанр (random или конкретный)
/spice 1|2|3 — жёсткость (1 мягко, 3 ядерно)
/window 200 — сколько сообщений брать по умолчанию
/topic here — писать фанфики в эту ветку (не засоряя чат)

<b>Служебное</b>
/stats — статистика периода
/model — какие модели установлены
/setmodel имя — сменить модель (админ)
/chatid — id этого чата
/ping — жива ли Ollama"""

START_TEXT = """Привет. Я — Шенсю, летописец этого чата.

Я читаю вашу переписку и пишу по ней фанфики: абсурдные, злые и очень личные.
Каждый получит своё. Кто-то — тёплое место в сюжете. Кто-то — позорную смерть
в первой главе. Кто именно — я не скажу. Сами догадаетесь.

Жми /help, чтобы увидеть команды. И да: добавь меня в группу и либо сделай
администратором, либо отключи privacy mode в @BotFather (/setprivacy → Disable),
иначе я не увижу вашу переписку и буду писать фанфики про пустоту."""


# --------------------------------------------------------------------- helpers


def _period_arg(command: CommandObject | None) -> str:
    return (command.args or "").strip() if command else ""


def _parse_period(arg: str, default_limit: int) -> tuple[int | None, int | None]:
    arg = (arg or "").strip()
    if not arg:
        return default_limit, None
    match = _PERIOD_RE.match(arg)
    if not match:
        return default_limit, None
    amount = int(match.group(1))
    unit = (match.group(2) or "").lower()
    if not unit:
        return max(5, min(amount, 5000)), None
    seconds = {"m": 60, "h": 3600, "d": 86400}[unit] * amount
    return 3000, int(time.time()) - seconds


async def _window(message: Message) -> int:
    stored = await state.db.get_setting(message.chat.id, "window")
    if stored and stored.isdigit():
        return max(20, min(5000, int(stored)))
    return state.settings.default_window


async def _get_rows(message: Message, arg: str) -> tuple[list, str]:
    limit, since = _parse_period(arg, await _window(message))
    rows = await state.db.fetch(message.chat.id, limit=limit, since_ts=since)
    return rows, arg


async def _out(message: Message) -> tuple[int, int | None, int | None]:
    """Куда публиковать результат: (chat_id, thread_id, reply_to).

    Читаем всегда весь чат, а пишем туда, где позвали. Если задана отдельная
    ветка для фанфиков — уходим в неё; реплай в этом случае не ставим, потому
    что ответить на сообщение из другой ветки Telegram не даст.
    """
    chat_id = message.chat.id
    raw = await state.db.get_setting(chat_id, "out_thread")
    target = int(raw) if raw and raw.lstrip("-").isdigit() else 0
    current = message.message_thread_id or 0
    if not target or target == current:
        return chat_id, message.message_thread_id, message.message_id
    return chat_id, target, None


async def _style(chat_id: int) -> str:
    return await state.db.get_setting(chat_id, "style", "random") or "random"


async def _spice(chat_id: int) -> int:
    raw = await state.db.get_setting(chat_id, "spice", str(state.settings.spice))
    try:
        return min(3, max(1, int(raw or 3)))
    except ValueError:
        return state.settings.spice


async def _is_admin(message: Message, bot: Bot) -> bool:
    user = message.from_user
    if user is None:
        return False
    if user.id in state.settings.admin_ids:
        return True
    if message.chat.type == "private":
        return not state.settings.admin_ids
    with contextlib.suppress(Exception):
        member = await bot.get_chat_member(message.chat.id, user.id)
        return member.status in ("administrator", "creator")
    return False


def _edit_interval(message: Message) -> float:
    """В группах лимит на редактирование жёстче — не частим."""
    return 1.5 if message.chat.type == "private" else 4.0


async def _busy(message: Message) -> bool:
    if state.lock(message.chat.id).locked():
        await message.reply(
            "⏳ Шенсю ещё строчит предыдущий опус. Дождись или напиши /cancel."
        )
        return True
    return False


def _split_chunks(text: str, size: int) -> list[str]:
    chunks: list[str] = []
    buf: list[str] = []
    length = 0
    for line in text.splitlines():
        if length + len(line) + 1 > size and buf:
            chunks.append("\n".join(buf))
            buf, length = [], 0
        if len(line) > size:
            if buf:
                chunks.append("\n".join(buf))
                buf, length = [], 0
            for i in range(0, len(line), size):
                chunks.append(line[i : i + size])
            continue
        buf.append(line)
        length += len(line) + 1
    if buf:
        chunks.append("\n".join(buf))
    return chunks or [text]


# -------------------------------------------------------------------- commands


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.reply(
        START_TEXT,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=HELP_BOARD,
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.reply(
        HELP_TEXT,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=HELP_BOARD,
    )


@router.message(Command("chatid"))
async def cmd_chatid(message: Message) -> None:
    chat_id = message.chat.id
    await message.reply(
        f"chat_id: <code>{chat_id}</code>\n"
        f"тип: {message.chat.type}\n"
        f"название: {escape(message.chat.title or message.chat.full_name or '—')}",
        parse_mode="HTML",
        reply_markup=_copy_board([("Скопировать id", str(chat_id))], per_row=1),
    )


@router.message(Command("ping"))
async def cmd_ping(message: Message) -> None:
    alive = await state.ollama.is_alive()
    if not alive:
        await message.reply(
            "💀 Ollama не отвечает. Запусти `ollama serve` и проверь OLLAMA_URL в .env."
        )
        return
    try:
        models = await state.ollama.list_models()
    except OllamaError as exc:
        await message.reply(f"💀 {escape(str(exc))}", parse_mode="HTML")
        return
    mark = "✅" if state.ollama.model in models else "⚠️"
    await message.reply(
        f"🟢 Ollama жива. Модель: {mark} <code>{escape(state.ollama.model)}</code>\n"
        f"Установлено моделей: {len(models)}",
        parse_mode="HTML",
    )


@router.message(Command("fic"))
async def cmd_fic(message: Message, command: CommandObject) -> None:
    if await _busy(message):
        return
    rows, _ = await _get_rows(message, _period_arg(command))
    if len(rows) < 5:
        await message.reply(
            "Тут не из чего лепить шедевр: меньше пяти сообщений. "
            "Либо я ещё не видел вашу переписку — проверь privacy mode у бота."
        )
        return
    await _generate(message, rows, saga=False)


@router.message(Command("saga"))
async def cmd_saga(message: Message, command: CommandObject) -> None:
    if await _busy(message):
        return
    rows, _ = await _get_rows(message, _period_arg(command))
    if len(rows) < 5:
        await message.reply("Для саги нужна хоть какая-то переписка. Пять сообщений минимум.")
        return
    await _generate(message, rows, saga=True)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message) -> None:
    task = state.tasks.get(message.chat.id)
    if task and not task.done():
        task.cancel()
        await message.reply("🛑 Остановил. Дальше пиши сам, у тебя неплохо получается.")
    else:
        await message.reply("Нечего отменять. Тишина, покой, благодать.")


@router.message(Command("last"))
async def cmd_last(message: Message) -> None:
    fics = await state.db.last_fics(message.chat.id, 1)
    if not fics:
        await message.reply("Я тут ещё ничего не сочинял. Начни с /fic.")
        return
    fic = fics[0]
    text = fic["text"]
    header = (
        f"📖 Последний опус · {fic['messages']} сообщ. · "
        f"{escape(fic['genre'] or '—')} · {escape(fic['model'] or '—')}\n\n"
    )
    body = md_to_tg_html(text)
    if len(body) > 3600:
        body = body[:3600] + "\n\n<i>…дальше пусть останется тайной.</i>"
    try:
        await message.reply(header + body, parse_mode="HTML")
    except TelegramBadRequest:
        await message.reply(header + re.sub(r"<[^>]+>", "", body))


@router.message(Command("topic"))
async def cmd_topic(message: Message, command: CommandObject, bot: Bot) -> None:
    chat_id = message.chat.id
    arg = _period_arg(command).lower()
    if arg and not await _is_admin(message, bot):
        await message.reply("Ветку выбирает админ группы. Остальным я и так пишу красиво.")
        return
    raw = await state.db.get_setting(chat_id, "out_thread")
    current = int(raw) if raw and raw.lstrip("-").isdigit() else 0

    if not arg:
        if not current:
            await message.reply(
                "🪶 Фанфики пишутся туда, где меня позвали.\n\n"
                "Хочешь отдельную ветку, чтобы не засорять чат: зайди в неё и напиши "
                "<code>/topic here</code>. Читать я при этом продолжу весь чат.\n"
                "/topic off — вернуть как было.",
                parse_mode="HTML",
                reply_markup=TOPIC_BOARD,
            )
        else:
            await message.reply(
                f"🪶 Фанфики и досье уходят в ветку <code>{current}</code>, "
                f"переписку читаю по всему чату.\n"
                f"<code>/topic here</code> — переключить на эту ветку\n"
                f"<code>/topic off</code> — вернуть в текущую",
                parse_mode="HTML",
                reply_markup=TOPIC_BOARD,
            )
        return

    if arg in ("off", "reset", "0", "выкл"):
        await state.db.delete_setting(chat_id, "out_thread")
        await message.reply("🪶 Готово: отвечаю там, где позвали.")
        return

    if arg in ("here", "тут", "здесь"):
        if message.chat.type == "private":
            await message.reply("В личке веток нет — тут я и так пишу только тебе.")
            return
        if not getattr(message.chat, "is_forum", False):
            await message.reply(
                "В этой группе нет веток — это обычный чат.\n"
                "Ветки бывают, если включить в настройках группы «Темы»."
            )
            return
        thread_id = message.message_thread_id or 0
        if thread_id == 0:
            await message.reply(
                "Ты в общей ветке. Зайди в ту, куда складывать фанфики, и повтори /topic here."
            )
            return
        await state.db.set_setting(chat_id, "out_thread", str(thread_id))
        await message.reply(
            f"🪶 Принято. Теперь всё сочинённое уходит сюда, в ветку "
            f"<code>{thread_id}</code>. Переписку читаю по всему чату.",
            parse_mode="HTML",
        )
        return

    if arg.isdigit():
        await state.db.set_setting(chat_id, "out_thread", str(int(arg)))
        await message.reply(f"🪶 Ветка для вывода: <code>{int(arg)}</code>.", parse_mode="HTML")
        return

    await message.reply(
        "Не понял. Варианты:\n"
        "/topic here — писать в эту ветку\n"
        "/topic off — писать туда, где позвали\n"
        "/topic — что сейчас настроено",
        reply_markup=TOPIC_BOARD,
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message, command: CommandObject) -> None:
    rows, _ = await _get_rows(message, _period_arg(command))
    if not rows:
        await message.reply("Статистика пустоты: ноль сообщений, ноль интриг.")
        return
    stats = build_stats(rows, state.settings.tz)
    await message.reply(
        format_stats(stats, state.settings.tz, rows),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


@router.message(Command("roast"))
async def cmd_roast(message: Message, command: CommandObject) -> None:
    if await _busy(message):
        return

    chat_id = message.chat.id
    target_id: int | None = None
    target_name = ""
    arg = _period_arg(command)

    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot:
        target_id = reply.from_user.id
        target_name = reply.from_user.full_name
    elif arg:
        found = await state.db.search_user(chat_id, arg)
        if found:
            target_id, target_name = found
    elif message.from_user:
        target_id = message.from_user.id
        target_name = message.from_user.full_name

    if target_id is None:
        await message.reply(
            "Не нашёл такого в летописях. Ответь на его сообщение или дай ник, "
            "который он тут использовал."
        )
        return

    rows = await state.db.fetch_user(chat_id, target_id, limit=300)
    if not rows:
        await message.reply(f"Про «{escape(target_name)}» у меня нет ни строчки. Пусть напишет.")
        return

    spice = await _spice(chat_id)
    transcript, _ = build_transcript(rows, state.settings.tz, max_chars=12000)
    msgs = prompts.build_roast_messages(
        target=target_name,
        transcript=transcript,
        spice=spice,
        total_messages=len(rows),
    )

    lock = state.lock(chat_id)
    out_chat, out_thread, out_reply = await _out(message)
    async with lock:
        state.tasks[chat_id] = asyncio.current_task()  # type: ignore[assignment]
        renderer = StreamRenderer(
            message.bot,
            out_chat,
            thread_id=out_thread,
            reply_to=out_reply,
            interval=_edit_interval(message),
            placeholder=f"🔪 Шенсю собирает досье на {target_name}…",
        )
        typing = asyncio.create_task(keep_typing(message.bot, out_chat, thread_id=out_thread))
        try:
            await renderer.start()
            async for piece in state.ollama.chat_stream(msgs, num_predict=900):
                await renderer.push(piece)
            await renderer.finish()
        except OllamaError as exc:
            await _report_ollama_error(message, renderer, exc)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await renderer.finish()
            raise
        finally:
            typing.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await typing
            state.tasks.pop(chat_id, None)


@router.message(Command("style"))
async def cmd_style(message: Message, command: CommandObject) -> None:
    chat_id = message.chat.id
    arg = _period_arg(command).lower()
    current = await _style(chat_id)
    if not arg:
        current_title = (
            "случайный жанр"
            if current == prompts.RANDOM_STYLE
            else prompts.GENRE_BY_KEY.get(current, prompts.GENRE_BY_KEY["fantasy"]).title
        )
        await message.reply(
            f"🎭 Сейчас: <b>{escape(current_title)}</b>\n\n"
            f"Сменить:\n{prompts.genre_list_text()}\n"
            f"/style random — пусть Шенсю решает сам",
            parse_mode="HTML",
            reply_markup=_style_board(),
        )
        return
    if arg == prompts.RANDOM_STYLE:
        await state.db.set_setting(chat_id, "style", arg)
        await message.reply("🎲 Жанр теперь случайный. Как и ваши шансы выглядеть достойно.")
        return
    if arg not in prompts.GENRE_BY_KEY:
        await message.reply("Такого жанра нет. Посмотри /style без аргументов.")
        return
    await state.db.set_setting(chat_id, "style", arg)
    await message.reply(f"🎭 Жанр закреплён: <b>{escape(prompts.GENRE_BY_KEY[arg].title)}</b>", parse_mode="HTML")


@router.message(Command("spice"))
async def cmd_spice(message: Message, command: CommandObject) -> None:
    arg = _period_arg(command)
    if not arg:
        current = await _spice(message.chat.id)
        await message.reply(
            f"🌶 Текущая жёсткость: <b>{current}/3</b>\n"
            f"1 — мягкая ирония\n2 — жёсткий стёб\n3 — ядерно",
            parse_mode="HTML",
            reply_markup=SPICE_BOARD,
        )
        return
    if not arg.isdigit() or not 1 <= int(arg) <= 3:
        await message.reply("Даю только 1, 2 или 3. Других режимов у меня нет.")
        return
    value = int(arg)
    await state.db.set_setting(message.chat.id, "spice", str(value))
    comments = {
        1: "Ладно, сегодня я добрый. Почти.",
        2: "Стёб включён. Пощады не будет, но и убивать не стану.",
        3: "ЯДЕРНО. Молись за свои сообщения.",
    }
    await message.reply(f"🌶 {comments[value]}")


@router.message(Command("window"))
async def cmd_window(message: Message, command: CommandObject) -> None:
    arg = _period_arg(command)
    if not arg:
        await message.reply(f"Сейчас по умолчанию беру {await _window(message)} сообщений.")
        return
    if not arg.isdigit() or not 20 <= int(arg) <= 5000:
        await message.reply("Нужно число от 20 до 5000.")
        return
    await state.db.set_setting(message.chat.id, "window", str(int(arg)))
    await message.reply(f"📏 По умолчанию беру {int(arg)} сообщений.")


@router.message(Command("model"))
async def cmd_model(message: Message) -> None:
    try:
        models = await state.ollama.list_models()
    except OllamaError as exc:
        await message.reply(f"💀 {escape(str(exc))}", parse_mode="HTML")
        return
    if not models:
        await message.reply("В Ollama нет ни одной модели. Выполни: ollama pull qwen2.5:7b")
        return
    current = state.ollama.model
    lines = [f"🧠 Сейчас: <code>{escape(current)}</code>", "", "<b>Установлены:</b>"]
    for name in models:
        lines.append(("✅ " if name == current else "▫️ ") + escape(name))
    lines.append("")
    lines.append("Сменить: /setmodel имя")
    await message.reply("\n".join(lines), parse_mode="HTML")


@router.message(Command("setmodel"))
async def cmd_setmodel(message: Message, command: CommandObject, bot: Bot) -> None:
    if not await _is_admin(message, bot):
        await message.reply("Не тебе менять мою модель. Пусть решает админ чата.")
        return
    name = _period_arg(command)
    if not name:
        await message.reply("Напиши так: /setmodel qwen2.5:7b")
        return
    try:
        models = await state.ollama.list_models()
    except OllamaError as exc:
        await message.reply(f"💀 {escape(str(exc))}", parse_mode="HTML")
        return
    if name not in models:
        await message.reply(
            f"Модели «{escape(name)}» нет. Доступно:\n"
            + "\n".join("• " + escape(m) for m in models[:25]),
            parse_mode="HTML",
        )
        return
    await state.db.set_setting(0, "model", name)
    state.ollama.model = name
    await message.reply(f"🧠 Теперь думаю моделью <code>{escape(name)}</code>.", parse_mode="HTML")


# ------------------------------------------------------------------ generation


async def _generate(message: Message, rows: list, *, saga: bool) -> None:
    settings = state.settings
    db = state.db
    ollama = state.ollama
    bot = message.bot
    chat_id = message.chat.id
    out_chat, out_thread, out_reply = await _out(message)
    tz = settings.tz
    rng = random.Random()

    style = await _style(chat_id)
    genre = prompts.pick_genre(None if style == prompts.RANDOM_STYLE else style, rng)
    spice = await _spice(chat_id)

    stats = build_stats(rows, tz)
    participants = stats.participants
    fav, hate = choose_drama(rows, rng)
    transcript, _ = build_transcript(
        rows,
        tz,
        max_chars=settings.max_context_chars * 4 if saga else settings.max_context_chars,
    )
    period = period_label(rows, tz)

    lock = state.lock(chat_id)
    async with lock:
        state.tasks[chat_id] = asyncio.current_task()  # type: ignore[assignment]
        renderer = StreamRenderer(
            bot,
            out_chat,
            thread_id=out_thread,
            reply_to=out_reply,
            interval=_edit_interval(message),
            placeholder=f"🖋 Шенсю пишет «{genre.title}»…",
        )
        typing = asyncio.create_task(keep_typing(bot, out_chat, thread_id=out_thread))
        status: Message | None = None
        try:
            if saga:
                chunks = _split_chunks(transcript, 5500)
                status = await message.reply(f"📜 Собираю хронику: 0/{len(chunks)}…")
                summaries: list[str] = []
                for i, chunk in enumerate(chunks):
                    with contextlib.suppress(Exception):
                        await status.edit_text(f"📜 Собираю хронику: {i + 1}/{len(chunks)}…")
                    try:
                        summary = await ollama.chat_once(
                            prompts.build_chunk_messages(
                                chunk, index=i + 1, total=len(chunks), spice=spice
                            ),
                            temperature=0.75,
                            num_predict=520,
                        )
                    except OllamaError:
                        summary = chunk[:500]
                    summaries.append(summary or chunk[:500])
                with contextlib.suppress(TelegramBadRequest):
                    await status.delete()
                status = None
                msgs = prompts.build_saga_messages(
                    summaries=summaries,
                    participants=participants,
                    genre=genre,
                    spice=spice,
                    fav=fav,
                    hate=hate,
                    period=period,
                    total_messages=len(rows),
                )
                num_predict = 2400
            else:
                msgs = prompts.build_fic_messages(
                    transcript=transcript,
                    participants=participants,
                    genre=genre,
                    spice=spice,
                    fav=fav,
                    hate=hate,
                    period=period,
                    total_messages=len(rows),
                    words=650,
                    chapters=4,
                )
                num_predict = 1600

            await renderer.start()
            async for piece in ollama.chat_stream(
                msgs,
                num_predict=num_predict,
                num_ctx=12288 if saga else 8192,
            ):
                await renderer.push(piece)
            await renderer.finish()
        except OllamaError as exc:
            await _report_ollama_error(message, renderer, exc)
            return
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await renderer.finish()
            raise
        finally:
            if status is not None:
                with contextlib.suppress(Exception):
                    await status.delete()
            typing.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await typing
            state.tasks.pop(chat_id, None)

    text = renderer.full.strip()
    if not text:
        return
    await db.save_fic(
        chat_id=chat_id,
        model=ollama.model,
        genre=genre.title,
        messages=len(rows),
        text=text,
    )
    spice_word = {1: "мягко", 2: "жёстко", 3: "ядерно"}[spice]
    meta = (
        f"📖 {len(rows)} сообщ. · {period}\n"
        f"🎭 {genre.title} · 🌶 жёсткость {spice}/3 ({spice_word}) · {ollama.model}"
    )
    with contextlib.suppress(TelegramBadRequest):
        await bot.send_message(
            out_chat,
            escape(meta),
            parse_mode="HTML",
            message_thread_id=out_thread,
            reply_to_message_id=out_reply,
            allow_sending_without_reply=True,
        )


async def _report_ollama_error(
    message: Message, renderer: StreamRenderer, exc: OllamaError
) -> None:
    log.warning("Ollama error: %s", exc)
    text = f"💀 {exc}"
    if renderer.full.strip():
        with contextlib.suppress(Exception):
            await renderer.finish()
        with contextlib.suppress(Exception):
            await message.bot.send_message(message.chat.id, text)
    else:
        with contextlib.suppress(Exception):
            await renderer.fail(text)


# ---------------------------------------------------------------- chat plumbing


def _detect_kind(message: Message) -> str | None:
    if message.sticker:
        return "sticker"
    if message.animation:
        return "animation"
    if message.video_note:
        return "video_note"
    if message.voice:
        return "voice"
    if message.audio:
        return "audio"
    if message.document:
        return "document"
    if message.photo:
        return "photo"
    if message.video:
        return "video"
    if message.poll:
        return "poll"
    if message.location:
        return "location"
    if message.contact:
        return "contact"
    if message.dice:
        return "dice"
    if message.text or message.caption:
        return "text"
    return None


async def _store(message: Message) -> None:
    kind = _detect_kind(message)
    if kind is None:
        return
    text = (message.text or message.caption or "").strip()
    if message.text and text.startswith("/"):
        return
    if message.from_user and message.from_user.is_bot:
        return
    if message.chat.type == "private":
        return

    user = message.from_user
    if user is not None:
        user_id = user.id
        username = user.username
        display_name = user.full_name
    elif message.sender_chat is not None:
        user_id = None
        username = None
        display_name = message.sender_chat.title or "канал"
    else:
        return

    reply_user_id = None
    reply_name = None
    if message.reply_to_message:
        source = message.reply_to_message
        if source.from_user:
            reply_user_id = source.from_user.id
            reply_name = source.from_user.full_name
        elif source.sender_chat:
            reply_name = source.sender_chat.title

    await state.db.add_message(
        chat_id=message.chat.id,
        message_id=message.message_id,
        thread_id=message.message_thread_id,
        user_id=user_id,
        username=username,
        display_name=display_name,
        text=text,
        kind=kind,
        reply_to_user_id=reply_user_id,
        reply_to_name=reply_name,
        ts=int(message.date.timestamp()),
    )


@logger_router.message(F.chat.type.in_({"group", "supergroup"}))
async def log_message(message: Message) -> None:
    if message.text and message.text.startswith("/"):
        return
    with contextlib.suppress(Exception):
        await _store(message)


@logger_router.edited_message(F.chat.type.in_({"group", "supergroup"}))
async def log_edited(message: Message) -> None:
    with contextlib.suppress(Exception):
        await _store(message)


@router.my_chat_member()
async def on_my_chat_member(update: ChatMemberUpdated, bot: Bot) -> None:
    if update.chat.type == "private":
        return
    old = update.old_chat_member.status
    new = update.new_chat_member.status
    if new in ("member", "administrator") and old in ("left", "kicked"):
        await bot.send_message(
            update.chat.id,
            "👋 Я Шенсю, летописец этого чата. Читаю переписку и пишу по ней злые фанфики.\n\n"
            "<b>Чтобы я видел всё</b>, сделай меня администратором или отключи privacy mode "
            "в @BotFather (/setprivacy → Disable). Иначе я увижу только команды и буду "
            "писать про пустоту.\n\n/help — что я умею.",
            parse_mode="HTML",
        )


@router.errors()
async def on_error(event: ErrorEvent) -> bool:
    log.exception("Handler error", exc_info=event.exception)
    update = event.update
    target = None
    if update.message:
        target = update.message
    elif update.edited_message:
        target = update.edited_message
    elif update.callback_query and update.callback_query.message:
        target = update.callback_query.message
    if target is not None:
        with contextlib.suppress(Exception):
            await target.reply(
                "💀 Что-то сломалось. Если это про Ollama — проверь, что она запущена. "
                "Если нет — смотри логи консоли."
            )
    return True
