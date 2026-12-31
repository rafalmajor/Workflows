"""Aktualizacja Google Kalendarza przez konto serwisowe.

Uwierzytelnianie: konto serwisowe Google (sekret GOOGLE_SA_JSON). Oba kalendarze
dzieci muszą być udostępnione kontu serwisowemu z prawem "Wprowadzanie zmian
do wydarzeń".

Stan workflow (hash ostatniego PDF, URL, koniec okna) trzymany jest w każdym
kalendarzu jako całodniowe wydarzenie z flagą 'state' - nie potrzebujemy osobnej
bazy ani plików.
"""

import asyncio
import json
from typing import Any

import httpx

from .config import google_sa_info

SCOPES = ["https://www.googleapis.com/auth/calendar"]
API = "https://www.googleapis.com/calendar/v3"
GENERATOR = "plan-lekcji-workflow"
STATE_DATE = "2030-01-01"  # data markerów stanu (poza oknami lekcji)
_CONCURRENCY = 3
_PACING_S = 0.3  # odstęp między zapisami (limity Calendar API)
_RETRY_STATUS = {429, 500, 502, 503}
_RETRY_BODY = ("rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded")


class CalendarError(RuntimeError):
    """Błąd API kalendarza Google."""


class GoogleCalendar:
    def __init__(self, sa_info: dict[str, Any] | None = None):
        from google.oauth2 import service_account  # lazy import

        sa_info = sa_info or google_sa_info()
        self._creds = service_account.Credentials.from_service_account_info(
            sa_info, scopes=SCOPES
        )
        self._http = httpx.AsyncClient(timeout=30.0)

    async def close(self) -> None:
        await self._http.aclose()

    async def _token(self) -> str:
        if not self._creds.valid:
            from google.auth.transport.requests import Request as AuthRequest

            await asyncio.to_thread(self._creds.refresh, AuthRequest())
        return self._creds.token

    async def _req(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
        attempts: int = 6,
    ) -> httpx.Response:
        last: Exception | None = None
        for i in range(1, attempts + 1):
            headers = {"Authorization": f"Bearer {await self._token()}"}
            try:
                r = await self._http.request(method, url, headers=headers, params=params, json=body)
                retryable = r.status_code in _RETRY_STATUS or (
                    r.status_code == 403
                    and any(s in r.text for s in _RETRY_BODY)
                )
                if retryable and i < attempts:
                    await asyncio.sleep(min(2**i, 45))
                    continue
                if r.status_code >= 400:
                    raise CalendarError(f"{method} {url} -> {r.status_code}: {r.text[:400]}")
                return r
            except httpx.HTTPError as e:
                last = e
                if i < attempts:
                    await asyncio.sleep(2**i)
                    continue
                raise CalendarError(f"{method} {url}: błąd sieci po {attempts} próbach: {e}") from last
        raise CalendarError(f"{method} {url}: nieudane po {attempts} próbach: {last}")

    # ---------- lista / usuwanie / dodawanie ----------

    async def _list_all(self, cal_id: str, params: dict) -> list[dict]:
        events: list[dict] = []
        params = dict(params)
        while True:
            r = await self._req("GET", f"{API}/calendars/{cal_id}/events", params=params)
            data = r.json()
            events.extend(data.get("items", []))
            token = data.get("nextPageToken")
            if not token:
                return events
            params["pageToken"] = token

    async def delete_window_events(self, cal_id: str, start: str, end: str) -> int:
        """Usuwa wszystkie nasze zdarzenia lekcji w oknie [start, end). Zwraca liczbę."""
        time_min = f"{start}T00:00:00Z"
        time_max = f"{end}T00:00:00Z"
        events = await self._list_all(
            cal_id,
            {
                "timeMin": time_min,
                "timeMax": time_max,
                "singleEvents": "true",
                "maxResults": 2500,
            },
        )
        ids = []
        for ev in events:
            private = (ev.get("extendedProperties") or {}).get("private") or {}
            if private.get("generator") == GENERATOR and private.get("type") != "state":
                ids.append(ev["id"])
        sem = asyncio.Semaphore(_CONCURRENCY)

        async def _delete(eid: str) -> None:
            async with sem:
                await self._req("DELETE", f"{API}/calendars/{cal_id}/events/{eid}")
                await asyncio.sleep(_PACING_S)

        await asyncio.gather(*[_delete(eid) for eid in ids])
        return len(ids)

    async def insert_lesson_events(self, cal_id: str, events: list[dict], tz: str) -> int:
        payloads = [_lesson_payload(e, tz) for e in events]
        sem = asyncio.Semaphore(_CONCURRENCY)

        async def _insert(payload: dict) -> None:
            async with sem:
                await self._req("POST", f"{API}/calendars/{cal_id}/events", body=payload)
                await asyncio.sleep(_PACING_S)

        await asyncio.gather(*[_insert(p) for p in payloads])
        return len(payloads)

    # ---------- stan ----------

    async def purge_all_events(self, cal_id: str, start: str, end: str) -> int:
        """Usuwa WSZYSTKIE zdarzenia w oknie [start, end) poza markerami stanu.

        Rekurencyjne serie sa rozwijane do wystapien (singleEvents), więc
        kasowane są tylko wystąpienia od 'start' wzwyż, nie historia.
        """
        events = await self._list_all(
            cal_id,
            {
                "timeMin": f"{start}T00:00:00Z",
                "timeMax": f"{end}T00:00:00Z",
                "singleEvents": "true",
                "maxResults": 2500,
            },
        )
        ids = []
        for ev in events:
            private = (ev.get("extendedProperties") or {}).get("private") or {}
            if private.get("type") == "state":
                continue
            ids.append(ev["id"])
        sem = asyncio.Semaphore(_CONCURRENCY)

        async def _delete(eid: str) -> None:
            async with sem:
                await self._req("DELETE", f"{API}/calendars/{cal_id}/events/{eid}")
                await asyncio.sleep(_PACING_S)

        await asyncio.gather(*[_delete(eid) for eid in ids])
        return len(ids)

    async def load_state(self, cal_id: str) -> dict[str, Any]:
        events = await self._list_all(
            cal_id,
            {"timeMin": f"{STATE_DATE}T00:00:00Z", "timeMax": "2030-01-05T00:00:00Z"},
        )
        for ev in events:
            private = (ev.get("extendedProperties") or {}).get("private") or {}
            if private.get("generator") == GENERATOR and private.get("type") == "state":
                try:
                    return json.loads(ev.get("description") or "{}")
                except json.JSONDecodeError:
                    return {}
        return {}

    async def save_state(self, cal_id: str, state: dict[str, Any]) -> None:
        events = await self._list_all(
            cal_id,
            {"timeMin": f"{STATE_DATE}T00:00:00Z", "timeMax": "2030-01-05T00:00:00Z"},
        )
        existing = None
        for ev in events:
            private = (ev.get("extendedProperties") or {}).get("private") or {}
            if private.get("generator") == GENERATOR and private.get("type") == "state":
                existing = ev
                break
        payload = {
            "summary": "⚙ Plan lekcji - stan workflow (nie usuwaj)",
            "description": json.dumps(state, ensure_ascii=False),
            "start": {"date": STATE_DATE},
            "end": {"date": "2030-01-02"},
            "extendedProperties": {"private": {"generator": GENERATOR, "type": "state"}},
        }
        if existing:
            await self._req(
                "PATCH",
                f"{API}/calendars/{cal_id}/events/{existing['id']}",
                body=payload,
            )
        else:
            await self._req("POST", f"{API}/calendars/{cal_id}/events", body=payload)


def _lesson_payload(e: dict, tz: str) -> dict:
    return {
        "summary": e["summary"],
        "location": e.get("location") or "",
        "description": e["description"],
        "start": {"dateTime": f"{e['date']}T{e['start']}:00", "timeZone": tz},
        "end": {"dateTime": f"{e['date']}T{e['end']}:00", "timeZone": tz},
        "extendedProperties": {"private": {"generator": GENERATOR}},
        "reminders": {"useDefault": False},
    }
