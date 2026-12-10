from __future__ import annotations

import asyncio
import contextlib
import re
import time

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import Message

TG_LIMIT = 4096
SOFT_LIMIT = 3300


def _inline(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", text)
    return text.replace("**", "").replace("__", "")


def md_to_tg_html(text: str) -> str:
    """Аккуратно переводит простой markdown модели в HTML для Telegram."""
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                out.append(f"<b>{_inline(title)}</b>")
                continue
        if re.fullmatch(r"[-—–_*]{3,}", stripped):
            out.append("—————")
            continue
        if stripped.startswith(">"):
            out.append("▎" + _inline(stripped.lstrip("> ").strip()))
            continue
        bullet = re.match(r"^[*+•-]\s+(.*)$", stripped)
        if bullet:
            out.append("• " + _inline(bullet.group(1)))
            continue
        if re.match(r"^(Глава|Часть)\s+\d+", stripped, re.IGNORECASE):
            out.append(f"<b>{_inline(stripped)}</b>")
            continue
        if re.match(r"^(Пролог|Эпилог)\b", stripped) and len(stripped) < 90:
            out.append(f"<b>{_inline(stripped)}</b>")
            continue
        moral = re.match(r"^(Мораль|Финал|Итог|Вердикт)\s*:\s*(.+)$", stripped, re.IGNORECASE)
        if moral:
            out.append(f"<b>{_inline(moral.group(1))}:</b> {_inline(moral.group(2))}")
            continue
        if stripped.startswith(("ДОСЬЕ НА:", "ВЕРДИКТ:", "Привычки:", "Пророчество:")):
            out.append(f"<b>{_inline(stripped)}</b>")
            continue
        out.append(_inline(line))
    return "\n".join(out)


def _split_point(text: str, limit: int) -> int:
    window = text[:limit]
    for sep in ("\n\n", "\n", ". ", " "):
        pos = window.rfind(sep)
        if pos >= int(limit * 0.55):
            cut = pos + len(sep)
            # не режем напополам жирный текст
            if (text[:cut].count("**") % 2) == 0:
                return cut
    return limit


class StreamRenderer:
    """Показывает генерацию вживую: редактирует сообщение по мере поступления текста."""

    def __init__(
        self,
        bot: Bot,
        chat_id: int,
        *,
        thread_id: int | None = None,
        reply_to: int | None = None,
        interval: float = 3.0,
        placeholder: str = "🖋 Шенсю точит перо…",
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.thread_id = thread_id
        self.reply_to = reply_to
        self.interval = interval
        self.placeholder = placeholder
        self.full = ""
        self.msgs: list[Message] = []
        self.starts: list[int] = [0]
        self.last_flush = 0.0
        self._started = False

    async def start(self) -> None:
        msg = await self.bot.send_message(
            self.chat_id,
            self.placeholder,
            message_thread_id=self.thread_id,
            reply_to_message_id=self.reply_to,
            allow_sending_without_reply=True,
        )
        self.msgs = [msg]
        self._started = True
        self.last_flush = time.monotonic()

    async def push(self, piece: str) -> None:
        self.full += piece
        now = time.monotonic()
        if now - self.last_flush >= self.interval:
            await self._render(final=False)
            self.last_flush = now

    async def fail(self, text: str) -> None:
        """Показывает ошибку вместо пустого сообщения."""
        if not self._started:
            await self.start()
        if self.full.strip():
            await self._render(final=True)
        await self._safe_edit(self.msgs[0], text)

    async def finish(self) -> None:
        if not self._started:
            await self.start()
        if not self.full.strip():
            await self._safe_edit(self.msgs[0], "Шенсю промолчал. Видимо, вы его доконали.")
            return
        await self._render(final=True)
        await self._pretty_up()

    # ------------------------------------------------------------------ internal

    async def _render(self, *, final: bool) -> None:
        while True:
            start = self.starts[-1]
            current = self.full[start:]
            if len(current) <= SOFT_LIMIT:
                break
            cut = _split_point(current, SOFT_LIMIT)
            head = current[:cut].rstrip()
            await self._safe_edit(self.msgs[-1], head)
            self.starts.append(start + cut)
            tail = self.full[self.starts[-1]:]
            new = await self.bot.send_message(
                self.chat_id,
                tail[:SOFT_LIMIT] or self.placeholder,
                message_thread_id=self.thread_id,
                reply_to_message_id=None,
            )
            self.msgs.append(new)
        await self._safe_edit(self.msgs[-1], self.full[self.starts[-1]:])


    async def _pretty_up(self) -> None:
        for i, msg in enumerate(self.msgs):
            start = self.starts[i]
            end = self.starts[i + 1] if i + 1 < len(self.starts) else len(self.full)
            chunk = self.full[start:end]
            if not chunk.strip():
                continue
            try:
                await msg.edit_text(md_to_tg_html(chunk), parse_mode="HTML")
            except TelegramBadRequest:
                with contextlib.suppress(TelegramBadRequest):
                    await msg.edit_text(chunk)

    async def _safe_edit(self, msg: Message, text: str) -> None:
        if not text.strip():
            return
        for _attempt in range(3):
            try:
                await msg.edit_text(text, parse_mode=None)
                return
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 0.5)
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return
                if "message to edit not found" in str(exc).lower():
                    return
                return


async def keep_typing(
    bot: Bot, chat_id: int, *, thread_id: int | None = None, interval: float = 4.0
) -> None:
    try:
        while True:
            with contextlib.suppress(Exception):
                await bot.send_chat_action(chat_id, "typing", message_thread_id=thread_id)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        raise
