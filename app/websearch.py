"""Поиск фактов для Шенсю: Википедия, Викицитатник, Викитека.

Облачных API с ключами не используем. Поисковики общего назначения (Google, Bing)
из скрипта отдают капчу или мусор, поэтому опираемся на открытые вики-проекты:
для «стих Баратынского» этого хватает с запасом.
"""

from __future__ import annotations

import asyncio
import html
import re
import time
from dataclasses import dataclass
from urllib.parse import quote

import httpx

CONTACT_UA = "ShensyuBot/1.0 (local telegram bot; contact: artem@localhost)"

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]{3,}")
_LATIN_RE = re.compile(r"[A-Za-z]{3,}")

_CACHE: dict[str, tuple[float, list[Fact]]] = {}
_CACHE_TTL = 3600.0


@dataclass(slots=True)
class Fact:
    title: str
    text: str
    url: str
    source: str

    def as_prompt_line(self, limit: int = 420) -> str:
        return f"— {self.title}: {cut(self.text, limit)} ({self.source})"


def _clean(text: str) -> str:
    text = _TAG_RE.sub(" ", text or "")
    text = html.unescape(text)
    return _SPACE_RE.sub(" ", text).strip()


def cut(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    for mark in (". ", "! ", "? ", "; "):
        pos = head.rfind(mark)
        if pos > limit * 0.5:
            return head[: pos + 1].strip()
    return head.rstrip(" ,;:—-") + "…"


# ------------------------------------------------------------------ источники


async def _json(
    client: httpx.AsyncClient, url: str, params: dict, deadline: float | None = None
) -> dict | None:
    for attempt in range(2):
        if deadline is not None and time.monotonic() >= deadline:
            return None
        try:
            response = await client.get(url, params=params)
        except Exception:
            return None
        if response.status_code == 429 and attempt == 0:
            try:
                wait = min(float(response.headers.get("retry-after") or 3), 6.0)
            except ValueError:
                wait = 3.0
            if deadline is not None:
                wait = min(wait, max(0.0, deadline - time.monotonic()))
            if wait <= 0:
                return None
            await asyncio.sleep(wait)
            continue
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except Exception:
            return None
        return data if isinstance(data, dict) else None
    return None


async def _mediawiki(
    client: httpx.AsyncClient,
    site: str,
    query: str,
    *,
    limit: int = 2,
    source: str = "вики",
    max_chars: int = 700,
    deadline: float | None = None,
) -> list[Fact]:
    """Один запрос на сайт: и поиск, и первые абзацы (generator=search)."""
    data = await _json(
        client,
        f"https://{site}/w/api.php",
        {
            "action": "query",
            "generator": "search",
            "gsrsearch": query,
            "gsrlimit": limit,
            "prop": "extracts",
            "exintro": 1,
            "explaintext": 1,
            "exlimit": "max",
            "redirects": 1,
            "format": "json",
        },
        deadline,
    )
    pages = ((data or {}).get("query") or {}).get("pages") or {}
    ordered = sorted(
        (page for page in pages.values() if isinstance(page, dict)),
        key=lambda page: page.get("index") or 99,
    )

    facts: list[Fact] = []
    for page in ordered:
        title = str(page.get("title") or "")
        text = _clean(page.get("extract") or "")
        if not title or not text or page.get("missing") is not None:
            continue
        facts.append(
            Fact(
                title=title,
                text=cut(text, max_chars),
                url=f"https://{site}/wiki/{quote(title.replace(' ', '_'), safe='')}",
                source=source,
            )
        )
    return facts


async def _ddg(client: httpx.AsyncClient, query: str, deadline: float | None = None) -> list[Fact]:
    """Мгновенные ответы DuckDuckGo: иногда дают готовый абзац без капчи."""
    data = await _json(
        client,
        "https://api.duckduckgo.com/",
        {"q": query, "format": "json", "no_html": 1, "skip_disambig": 0},
        deadline,
    )
    if not data:
        return []
    facts: list[Fact] = []
    abstract = _clean(data.get("AbstractText") or "")
    if abstract:
        facts.append(
            Fact(
                title=_clean(data.get("Heading") or query),
                text=cut(abstract, 600),
                url=str(data.get("AbstractURL") or ""),
                source="duckduckgo",
            )
        )
    for topic in (data.get("RelatedTopics") or [])[:10]:
        if not isinstance(topic, dict):
            continue
        text = _clean(topic.get("Text") or "")
        url = str(topic.get("FirstURL") or "")
        if text and url:
            facts.append(Fact(title=cut(text, 70), text=cut(text, 400), url=url, source="duckduckgo"))
        if len(facts) >= 3:
            break
    return facts


# ------------------------------------------------------------------ оркестрация


def _dedup(facts: list[Fact]) -> list[Fact]:
    seen: set[tuple[str, str]] = set()
    out: list[Fact] = []
    for fact in facts:
        key = (fact.title.lower(), fact.source)
        if key in seen or not fact.text:
            continue
        seen.add(key)
        out.append(fact)
    return out


def _cached(query: str) -> list[Fact] | None:
    hit = _CACHE.get(query)
    if not hit:
        return None
    stamp, facts = hit
    if time.time() - stamp > _CACHE_TTL:
        _CACHE.pop(query, None)
        return None
    return facts


async def _search_once(query: str, *, proxy: str, timeout: float, deadline: float) -> list[Fact]:
    headers = {"User-Agent": CONTACT_UA, "Accept-Language": "ru,en;q=0.8"}
    sites = [("ru.wikipedia.org", "Википедия"), ("ru.wikiquote.org", "Викицитатник")]
    if _CYRILLIC_RE.search(query):
        sites.append(("ru.wikisource.org", "Викитека"))
    if _LATIN_RE.search(query):
        sites.insert(0, ("en.wikipedia.org", "Wikipedia"))

    facts: list[Fact] = []
    try:
        async with httpx.AsyncClient(
            proxy=proxy or None,
            timeout=httpx.Timeout(timeout, connect=min(8.0, timeout)),
            follow_redirects=True,
            headers=headers,
            trust_env=False,
        ) as client:
            for site, source in sites:
                if time.monotonic() >= deadline:
                    break
                found = await _mediawiki(
                    client, site, query, limit=2, source=source, deadline=deadline
                )
                facts.extend(found)
                await asyncio.sleep(0.35)
            if time.monotonic() < deadline:
                facts.extend(await _ddg(client, query, deadline))
    except Exception:
        # Если сеть отвалилась на середине — отдаём то, что успели.
        if not facts:
            return []
    return _dedup(facts)


async def search(
    query: str,
    *,
    proxy: str = "",
    timeout: float = 16.0,
    limit: int = 4,
) -> list[Fact]:
    query = " ".join((query or "").split())[:160]
    if not query:
        return []
    cached = _cached(query)
    if cached is not None:
        return cached[:limit]

    for attempt_proxy in ([proxy, ""] if proxy else [""]):
        deadline = time.monotonic() + timeout
        facts = await _search_once(
            query, proxy=attempt_proxy, timeout=timeout, deadline=deadline
        )
        if facts:
            _CACHE[query] = (time.time(), facts)
            return facts[: max(1, min(limit, 6))]
    return []


def format_for_prompt(facts: list[Fact], limit: int = 5) -> str:
    return "\n".join(fact.as_prompt_line() for fact in facts[:limit])
