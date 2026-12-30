"""Rozłożenie tygodniowej siatki lekcji na konkretne daty.

Okno zdarzeń: od dziś do końca 'weeks_ahead' tygodni, ograniczone końcem roku
szkolnego. Weekendy oraz dni wolne z harmonogramu roku są pomijane.
"""

import base64
from datetime import date, timedelta
from typing import Any

from .config import app_config, harmonogram, subject_names

DAY_NAMES = ["Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek"]


def _dates_range(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def days_off(harm: dict[str, Any] | None = None) -> dict[str, str]:
    """Mapa {data_iso: powód} wszystkich dni wolnych (dni wolne + dyrektorskie)."""
    harm = harm or harmonogram()
    out: dict[str, str] = {}
    for entry in list(harm.get("dni_wolne", [])) + list(harm.get("dni_dyrektorskie", [])):
        od = date.fromisoformat(entry["od"])
        do = date.fromisoformat(entry.get("do") or entry["od"])
        for d in _dates_range(od, do):
            out[d.isoformat()] = entry.get("powod", "dzień wolny")
    return out


def calendar_window(today: date | None = None, cfg: dict | None = None) -> dict[str, str]:
    """Zwraca {start, end, end_iso} okna zdarzeń."""
    cfg = cfg or app_config()
    harm = harmonogram()
    today = today or date.today()
    end = today + timedelta(weeks=int(cfg.get("weeks_ahead", 8)))
    end_of_year = date.fromisoformat(harm["koniec_roku"])
    if end > end_of_year:
        end = end_of_year
    return {"start": today.isoformat(), "end": end.isoformat(), "end_iso": end.isoformat()}


def _display_title(title_code: str, names: dict[str, str]) -> str:
    key = " ".join(title_code.split()).upper()
    return names.get(key, title_code)


def kid_events(grid: dict[str, Any], kid: dict[str, Any], window: dict[str, str]) -> list[dict[str, Any]]:
    """Buduje listę zdarzeń kalendarzowych dla jednego dziecka w oknie."""
    names = subject_names()
    free = days_off()
    start = date.fromisoformat(window["start"])
    end = date.fromisoformat(window["end"])
    plan_date = grid.get("generated")
    events: list[dict[str, Any]] = []
    for d in _dates_range(start, end):
        if d.weekday() >= 5:  # weekend
            continue
        iso = d.isoformat()
        if iso in free:
            continue
        for lesson in grid["lessons"]:
            if lesson["day"] != d.weekday():
                continue
            title = _display_title(lesson["title_code"], names)
            desc_parts = [f"Przedmiot: {lesson['title_code']}"]
            if lesson.get("teacher"):
                desc_parts.append(f"Nauczyciel: {lesson['teacher']}")
            if lesson.get("room"):
                desc_parts.append(f"Sala: {lesson['room']}")
            if lesson.get("group"):
                desc_parts.append(f"Grupa: {lesson['group']}")
            if lesson.get("flag_d"):
                desc_parts.append("W planie oznaczone 'D' (kontynuacja bloku)")
            if plan_date:
                desc_parts.append(f"Plan wygenerowany: {plan_date}")
            desc_parts.append("Utworzone automatycznie przez workflow plan-lekcji-update")
            events.append(
                {
                    "date": iso,
                    "start": lesson["start"],
                    "end": lesson["end"],
                    "summary": f"{title} ({lesson['room']})" if lesson.get("room") else title,
                    "description": "; ".join(desc_parts),
                    "location": lesson.get("room") or "",
                }
            )
    return events


def weekly_summary(grids: dict[str, Any], window: dict[str, str]) -> str:
    """Zestawienie lekcji dzień po dniu dla bieżącego tygodnia (do maila)."""
    cfg = app_config()
    names = subject_names()
    free = days_off()
    today = date.fromisoformat(window["start"])
    monday = today - timedelta(days=today.weekday())
    lines: list[str] = []
    for kid in cfg["kids"]:
        grid = grids.get(kid["class_id"])
        if not grid:
            continue
        lines.append("")
        lines.append(f"{kid['name'].upper()} (klasa {kid['class_id'].upper()})")
        lines.append("-" * 40)
        for di in range(5):
            d = monday + timedelta(days=di)
            iso = d.isoformat()
            day_line = f"{DAY_NAMES[di]} {iso}"
            if iso in free:
                lines.append(f"{day_line}: dzień wolny ({free[iso]})")
                continue
            todays = [l for l in grid["lessons"] if l["day"] == di]
            if not todays:
                lines.append(f"{day_line}: brak lekcji")
                continue
            lines.append(f"{day_line}:")
            for l in todays:
                title = _display_title(l["title_code"], names)
                room = f", sala {l['room']}" if l.get("room") else ""
                lines.append(f"  {l['start']}-{l['end']}  {title}{room}")
    return "\n".join(lines)


def calendar_link(calendar_id: str) -> str:
    """Link otwierający kalendarz Google."""
    b64 = base64.b64encode(calendar_id.encode()).decode()
    return f"https://calendar.google.com/calendar/u/0?cid={b64}"
