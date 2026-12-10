from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .config import Settings
    from .db import Database
    from .ollama_client import Ollama


class AppState:
    def __init__(self) -> None:
        self.settings: "Settings"
        self.db: "Database"
        self.ollama: "Ollama"
        self.locks: dict[int, asyncio.Lock] = {}
        self.tasks: dict[int, asyncio.Task] = {}

    def lock(self, chat_id: int) -> asyncio.Lock:
        lock = self.locks.get(chat_id)
        if lock is None:
            lock = self.locks[chat_id] = asyncio.Lock()
        return lock


state = AppState()
