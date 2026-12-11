from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int_list(raw: str) -> tuple[int, ...]:
    out: list[int] = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            out.append(int(chunk))
    return tuple(out)


@dataclass(slots=True)
class Settings:
    bot_token: str
    ollama_url: str
    model: str
    admin_ids: tuple[int, ...]
    default_window: int
    max_context_chars: int
    spice: int
    tz_name: str
    db_path: Path
    tg_proxy: str = ""
    search_enabled: bool = True
    search_proxy: str = ""
    stream_edit_interval: float = 3.0
    tz: ZoneInfo = field(init=False)

    def __post_init__(self) -> None:
        if not self.search_proxy:
            self.search_proxy = self.tg_proxy
        try:
            self.tz = ZoneInfo(self.tz_name)
        except Exception:
            try:
                self.tz = ZoneInfo("UTC")
            except Exception:
                self.tz = timezone.utc  # type: ignore[assignment]


def load_settings() -> Settings:
    db_path = Path(os.getenv("DB_PATH", "data/bot.db"))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    return Settings(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        ollama_url=os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
        model=os.getenv("OLLAMA_MODEL", "qwen2.5:7b").strip(),
        admin_ids=_int_list(os.getenv("ADMIN_IDS", "")),
        default_window=max(20, int(os.getenv("DEFAULT_WINDOW", "200") or 200)),
        max_context_chars=max(2000, int(os.getenv("MAX_CONTEXT_CHARS", "16000") or 16000)),
        spice=min(3, max(1, int(os.getenv("SPICE", "3") or 3))),
        tz_name=os.getenv("TZ", "Europe/Moscow").strip() or "Europe/Moscow",
        db_path=db_path,
        tg_proxy=os.getenv("TG_PROXY", "").strip(),
        search_enabled=os.getenv("SEARCH_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off"),
        search_proxy=os.getenv("SEARCH_PROXY", "").strip(),
    )
