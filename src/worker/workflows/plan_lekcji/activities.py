"""Aktywności workflow: szukanie PDF, pobieranie, parsowanie, kalendarz, e-mail."""

import base64
import hashlib
from datetime import date, datetime
from typing import Any

import mistralai.workflows as workflows

from . import calendar as calmod
from . import mailer
from . import planner
from .config import app_config
from .discovery import download_pdf, find_latest_plan_pdf
from .pdf_parser import parse_pdf, validate_grids


def _kid_calendar(kid_name: str) -> str:
    cfg = app_config()
    for kid in cfg["kids"]:
        if kid["name"] == kid_name:
            return kid["calendar_id"]
    raise KeyError(f"Nieznane dziecko: {kid_name}")


@workflows.activity(name="load-config")
async def load_config() -> dict[str, Any]:
    """Konfiguracja workflow z plików JSON.

    Odczyt plików musi być w aktywności: sandbox determinizmu Temporala
    blokuje open() w kodzie workflow.
    """
    return app_config()


@workflows.activity(name="purge-calendars")
async def purge_calendars() -> dict[str, Any]:
    """Kasuje wszystkie zdarzenia w kalendarzach dzieci od wczoraj wzwyż.

    Markery stanu workflow (2030) są zachowywane, żeby codzienny run
    nie odtworzył lekcji po czyszczeniu.
    """
    from datetime import date, timedelta

    start = (date.today() - timedelta(days=1)).isoformat()
    end = "2031-01-05"
    cfg = app_config()
    gcal = calmod.GoogleCalendar()
    try:
        stats: dict[str, Any] = {}
        for kid in cfg["kids"]:
            stats[kid["name"]] = await gcal.purge_all_events(
                kid["calendar_id"], start, end
            )
        return {"start": start, "end": end, "calendars": stats}
    finally:
        await gcal.close()


@workflows.activity(name="find-plan-url")
async def find_plan_url(fallback_url: str | None = None) -> dict[str, Any]:
    """Krok 1: znajdź aktualny link do PDF z planem na stronie szkoły."""
    return await find_latest_plan_pdf(fallback_url)


@workflows.activity(name="fetch-plan-pdf")
async def fetch_plan_pdf(url: str) -> dict[str, Any]:
    """Krok 2: pobierz PDF i policz hash (detekcja zmian)."""
    data = await download_pdf(url)
    return {
        "url": url,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "pdf_b64": base64.b64encode(data).decode(),
    }


@workflows.activity(name="parse-plan-pdf")
async def parse_plan_pdf(
    pdf_b64: str, classes: list[str], debug: bool = False
) -> dict[str, Any]:
    """Krok 3-6: kroi PDF po klasach, odczytuje lekcje i waliduje dane."""
    data = base64.b64decode(pdf_b64)
    grids = parse_pdf(data, classes, debug=debug)
    if debug:
        # zrzuty diagnostyczne mogą nie mieć lekcji - bez walidacji
        return {"grids": grids, "warnings": []}
    warnings = validate_grids(grids)
    for cid, grid in grids.items():
        grid["lesson_count"] = len(grid["lessons"])
    return {"grids": grids, "warnings": warnings}


@workflows.activity(name="build-plan")
async def build_plan(grids: dict[str, Any], today_iso: str | None = None) -> dict[str, Any]:
    """Krok 7: rozłóż plan na tygodnie i dni zajęć (okno od dziś)."""
    cfg = app_config()
    today = date.fromisoformat(today_iso) if today_iso else date.today()
    window = planner.calendar_window(today)
    events: dict[str, list[dict]] = {}
    for kid in cfg["kids"]:
        grid = grids.get(kid["class_id"])
        if grid is None:
            raise ValueError(f"Brak siatki lekcji klasy {kid['class_id']}")
        events[kid["name"]] = planner.kid_events(grid, kid, window)
    summary = planner.weekly_summary(grids, window)
    return {"events": events, "window": window, "summary": summary}


@workflows.activity(name="load-state")
async def load_state() -> dict[str, Any]:
    """Odczytuje stan (hash ostatniego PDF, URL, koniec okna) z kalendarza."""
    gcal = calmod.GoogleCalendar()
    try:
        cal_id = app_config()["kids"][0]["calendar_id"]
        state = await gcal.load_state(cal_id)
        return state if isinstance(state, dict) else {}
    finally:
        await gcal.close()


@workflows.activity(name="update-calendars")
async def update_calendars(events: dict[str, Any], window: dict[str, Any]) -> dict[str, Any]:
    """Krok 8: usuwa nasze stare zdarzenia w oknie i tworzy nowe."""
    cfg = app_config()
    tz = cfg.get("timezone", "Europe/Warsaw")
    gcal = calmod.GoogleCalendar()
    stats: dict[str, Any] = {}
    try:
        for kid_name, evs in events.items():
            cal_id = _kid_calendar(kid_name)
            deleted = await gcal.delete_window_events(
                cal_id, window["start"], window["end"]
            )
            created = await gcal.insert_lesson_events(cal_id, evs, tz)
            stats[kid_name] = {"deleted": deleted, "created": created}
    finally:
        await gcal.close()
    return stats


@workflows.activity(name="save-state")
async def save_state(pdf_hash: str, pdf_url: str, window_end: str) -> None:
    """Krok 9: zapisuje nowy stan dopiero po udanej aktualizacji kalendarzy."""
    gcal = calmod.GoogleCalendar()
    try:
        state = {
            "pdf_hash": pdf_hash,
            "pdf_url": pdf_url,
            "window_end": window_end,
            "updated_at": datetime.utcnow().isoformat(timespec="seconds"),
        }
        for kid in app_config()["kids"]:
            await gcal.save_state(kid["calendar_id"], state)
    finally:
        await gcal.close()


@workflows.activity(name="send-summary-email")
async def send_summary_email(
    pdf_b64: str, info: dict[str, Any], summary: str, stats: dict[str, Any]
) -> None:
    """Krok 10: mail z PDF planu, linkami do kalendarzy i zestawieniem tygodnia."""
    pdf = base64.b64decode(pdf_b64)
    await mailer.send_summary(info, summary, stats, pdf)


@workflows.activity(name="send-alarm-email")
async def send_alarm_email(error_text: str) -> None:
    """Mail alarmowy przy każdym błędzie walidacji lub wykonania."""
    await mailer.send_alarm(error_text)
