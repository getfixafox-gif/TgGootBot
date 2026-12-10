from __future__ import annotations

import json
from typing import AsyncIterator, Sequence

import httpx


class OllamaError(RuntimeError):
    pass


class Ollama:
    def __init__(self, url: str, model: str) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=None, write=60.0, pool=5.0),
            trust_env=False,
        )

    async def close(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ models

    async def list_models(self) -> list[str]:
        try:
            r = await self._client.get(f"{self.url}/api/tags", timeout=10.0)
            r.raise_for_status()
            data = r.json()
        except Exception as exc:
            raise OllamaError(f"Ollama недоступна: {exc}") from exc
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]

    async def is_alive(self) -> bool:
        try:
            r = await self._client.get(f"{self.url}/api/tags", timeout=5.0)
            return r.status_code == 200
        except Exception:
            return False

    # -------------------------------------------------------------------- chat

    async def chat_stream(
        self,
        messages: Sequence[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.85,
        top_p: float = 0.9,
        num_predict: int = 1400,
        num_ctx: int = 8192,
        seed: int | None = None,
    ) -> AsyncIterator[str]:
        payload = {
            "model": model or self.model,
            "messages": list(messages),
            "stream": True,
            "keep_alive": "30m",
            "options": {
                "temperature": temperature,
                "top_p": top_p,
                "num_predict": num_predict,
                "num_ctx": num_ctx,
                "repeat_penalty": 1.08,
                **({"seed": seed} if seed is not None else {}),
            },
        }
        try:
            async with self._client.stream(
                "POST", f"{self.url}/api/chat", json=payload
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    raise OllamaError(_describe_http_error(resp.status_code, body, payload["model"]))
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("error"):
                        raise OllamaError(str(data["error"]))
                    piece = (data.get("message") or {}).get("content") or ""
                    if piece:
                        yield piece
                    if data.get("done"):
                        break
        except httpx.ConnectError as exc:
            raise OllamaError(
                "Не могу подключиться к Ollama. Запусти её командой `ollama serve` "
                "и проверь OLLAMA_URL в .env."
            ) from exc
        except httpx.ReadTimeout as exc:
            raise OllamaError("Ollama думала слишком долго и отвалилась по таймауту.") from exc

    async def chat_once(
        self,
        messages: Sequence[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.8,
        num_predict: int = 600,
        num_ctx: int = 8192,
    ) -> str:
        parts: list[str] = []
        async for piece in self.chat_stream(
            messages,
            model=model,
            temperature=temperature,
            num_predict=num_predict,
            num_ctx=num_ctx,
        ):
            parts.append(piece)
        return "".join(parts).strip()


def _describe_http_error(status: int, body: str, model: str) -> str:
    low = body.lower()
    if "not found" in low or status == 404:
        return (
            f"Модель «{model}» не найдена в Ollama. "
            f"Выполни: ollama pull {model} — или смени модель через /setmodel."
        )
    if "memory" in low or "oom" in low:
        return "Ollama не хватило памяти на эту модель. Возьми модель поменьше (например, 7b)."
    return f"Ollama вернула ошибку {status}: {body[:400]}"
