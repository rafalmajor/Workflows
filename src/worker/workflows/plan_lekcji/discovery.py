"""Znajdowanie aktualnego PDF z planem lekcji na stronie szkoły (SP 56 Szczecin).

Strona działa na WordPressie, więc najbardziej wiarygodnym źródłem jest REST API
mediów (lista przesłanych plików). Gdy API nie odpowiada, przeszukiwana jest
strona "Plan lekcji" i strona główna pod kątem linków do PDF.
"""

import asyncio
import html
import re
from typing import Any

import httpx

from .config import app_config

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class DiscoveryError(RuntimeError):
    """Nie udało się znaleźć aktualnego PDF z planem."""


def _is_plan_title(title: str, pattern: str) -> bool:
    return re.search(pattern, title, re.IGNORECASE) is not None


async def find_latest_plan_pdf(fallback_url: str | None = None) -> dict[str, Any]:
    """Zwraca {'url', 'date', 'title'} najnowszego PDF z planem klas.

    Kolejność prób:
    1. WordPress REST API (media search) - oficjalna lista plików z datami.
    2. Strona "Plan lekcji" oraz strona główna - linki do PDF w HTML.
    3. Ostatni znany URL (ze stanu workflow), jeśli podano.
    """
    cfg = app_config()
    site = cfg["site_url"].rstrip("/")
    errors: list[str] = []

    async with httpx.AsyncClient(
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": _UA, "Accept-Language": "pl-PL,pl;q=0.9"},
    ) as client:
        # 1. WordPress REST API
        api = f"{site}/wp-json/wp/v2/media"
        try:
            r = await client.get(
                api,
                params={
                    "search": cfg["media_search_query"],
                    "per_page": 20,
                    "_fields": "source_url,title,date",
                },
            )
            r.raise_for_status()
            items = r.json()
            pattern = cfg["plan_title_pattern"]
            pdfs = []
            for item in items:
                url = str(item.get("source_url", ""))
                title = html.unescape(str((item.get("title") or {}).get("rendered", ""))).strip()
                if url.lower().endswith(".pdf") and _is_plan_title(title, pattern):
                    pdfs.append({"url": url, "date": item.get("date", ""), "title": title})
            if pdfs:
                best = max(pdfs, key=lambda p: p["date"])
                return best
            errors.append("WP REST: brak pasujących PDF")
        except (httpx.HTTPError, ValueError) as e:
            errors.append(f"WP REST niedostępny: {e}")

        # 2. Przeszukiwanie stron z linkami
        link_re = re.compile(r"""href=["']([^"']*plan[^"']*\.pdf)["']""", re.IGNORECASE)
        for page_path in cfg.get("plan_pages", ["/plan-lekcji/", "/"]):
            try:
                r = await client.get(f"{site}{page_path}")
                r.raise_for_status()
                links = link_re.findall(r.text)
                if links:
                    url = links[0]
                    # normalizuj względne
                    if url.startswith("/"):
                        url = f"{site}{url}"
                    return {"url": url, "date": None, "title": "znaleziony na stronie"}
            except httpx.HTTPError as e:
                errors.append(f"{page_path}: {e}")

        # 3. Ostatni znany URL
        if fallback_url:
            return {"url": fallback_url, "date": None, "title": "ostatni znany URL"}

    raise DiscoveryError(
        "Nie znaleziono PDF z planem lekcji. Próby: " + " | ".join(errors)
    )


async def download_pdf(url: str, attempts: int = 3) -> bytes:
    """Pobiera PDF z planem; ponawia przy błędach sieciowych."""
    last_exc: Exception | None = None
    async with httpx.AsyncClient(
        timeout=60.0,
        follow_redirects=True,
        headers={"User-Agent": _UA, "Accept": "application/pdf,*/*"},
    ) as client:
        for attempt in range(1, attempts + 1):
            try:
                r = await client.get(url)
                r.raise_for_status()
                if not r.content.lstrip()[:1024].startswith(b"%PDF"):
                    raise ValueError("Pobrany plik nie jest PDF-em")
                return r.content
            except Exception as e:  # noqa: BLE001 - ponawianie wszystkich błędów pobrania
                last_exc = e
                if attempt < attempts:
                    await asyncio.sleep(5 * attempt)
    raise RuntimeError(f"Nie udało się pobrać PDF ({url}) po {attempts} próbach: {last_exc}")
