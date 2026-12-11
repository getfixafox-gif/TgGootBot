from __future__ import annotations

import asyncio
import contextlib
import logging
import logging.handlers
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import BotCommand
from aiogram.utils.backoff import BackoffConfig

from app.config import load_settings
from app.db import Database
from app.handlers import logger_router, router
from app.ollama_client import Ollama
from app.state import state

COMMANDS = [
    BotCommand(command="fic", description="Фанфик по последним сообщениям"),
    BotCommand(command="saga", description="Большая сага с хроникой"),
    BotCommand(command="roast", description="Досье на человека (ответом на сообщение)"),
    BotCommand(command="search", description="Справка из Википедии и Викитеки"),
    BotCommand(command="stats", description="Статистика периода"),
    BotCommand(command="style", description="Жанр фанфика"),
    BotCommand(command="spice", description="Жёсткость 1–3"),
    BotCommand(command="last", description="Последний фанфик"),
    BotCommand(command="cancel", description="Остановить генерацию"),
    BotCommand(command="model", description="Модели Ollama"),
    BotCommand(command="setmodel", description="Сменить модель"),
    BotCommand(command="window", description="Сколько сообщений брать"),
    BotCommand(command="topic", description="Ветка для фанфиков"),
    BotCommand(command="ping", description="Проверить Ollama"),
    BotCommand(command="chatid", description="ID этого чата"),
    BotCommand(command="help", description="Все команды"),
]


def _make_session(proxy: str) -> AiohttpSession | None:
    if not proxy:
        return None
    try:
        return AiohttpSession(proxy=proxy)
    except ImportError as exc:
        raise SystemExit(
            "Для TG_PROXY нужен пакет aiohttp-socks. Выполни: pip install aiohttp-socks"
        ) from exc


TELEGRAM_HINT = (
    "Telegram недоступен с этой машины. Варианты:\n"
    "  1) включить VPN и запустить снова (бот подождёт до 2 минут, если VPN поднимается не сразу);\n"
    "  2) прописать прокси в .env:\n"
    "       TG_PROXY=socks5://127.0.0.1:1080\n"
    "       TG_PROXY=http://127.0.0.1:8080"
)


async def _wait_for_telegram(bot: Bot, log: logging.Logger, tries: int = 12, delay: float = 10.0):
    """Ждём Telegram с запасом: VPN часто включают уже после запуска бота."""
    last: Exception | None = None
    for attempt in range(1, tries + 1):
        try:
            return await asyncio.wait_for(bot.get_me(), timeout=15)
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 — причин много: DNS, таймаут, TLS
            last = exc
            if attempt == tries:
                break
            log.warning(
                "Telegram не отвечает (попытка %d/%d), жду %.0f с. Включи VPN, если ещё нет.",
                attempt,
                tries,
                delay,
            )
            await asyncio.sleep(delay)
    log.error(
        "Не смог подключиться к Telegram: %s",
        f"{type(last).__name__}: {last}" if str(last) else type(last).__name__,
    )
    log.error(TELEGRAM_HINT)
    return None


async def main() -> int:
    settings = load_settings()
    log_file = settings.db_path.parent / "bot.log"
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    with contextlib.suppress(OSError):
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=5_000_000, backupCount=2, encoding="utf-8"
            )
        )

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )
    log = logging.getLogger("bot")

    if not settings.bot_token or settings.bot_token.startswith("123456789:"):
        print(
            "\n[!] Не задан BOT_TOKEN.\n"
            "    1. Скопируй .env.example в .env\n"
            "    2. Вставь токен от @BotFather\n\n",
            file=sys.stderr,
        )
        return 1

    db = Database(settings.db_path)
    await db.connect()
    stored_model = await db.get_setting(0, "model")
    model = stored_model or settings.model
    ollama = Ollama(settings.ollama_url, model)

    state.settings = settings
    state.db = db
    state.ollama = ollama

    bot = Bot(
        settings.bot_token,
        session=_make_session(settings.tg_proxy),
        default=DefaultBotProperties(parse_mode=None),
    )
    dp = Dispatcher()
    dp.include_router(router)
    dp.include_router(logger_router)

    log.info("База: %s", settings.db_path)
    log.info("Ollama: %s · модель: %s", settings.ollama_url, model)
    if not await ollama.is_alive():
        log.warning("Ollama не отвечает. Запусти `ollama serve`, иначе фанфики не выйдут.")

    try:
        me = await _wait_for_telegram(bot, log)
        if me is None:
            return 2
        with contextlib.suppress(Exception):
            await bot.set_my_commands(COMMANDS)
        log.info("Бот @%s на связи. Погнали.", me.username)
        log.info(
            "Связь с Telegram теперь держится сама: если VPN моргнёт или сеть отвалится, "
            "бот переподключится, а не умрёт."
        )
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
            drop_pending_updates=False,
            backoff_config=BackoffConfig(
                min_delay=1.0,
                max_delay=30.0,
                factor=1.5,
                jitter=0.2,
            ),
        )
    except (KeyboardInterrupt, SystemExit):
        log.info("Выключаюсь.")
    finally:
        await ollama.close()
        await db.close()
        await bot.session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
