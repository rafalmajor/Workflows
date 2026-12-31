"""Rozłożenie tygodniowej siatki lekcji na konkretne daty.

Okno zdarzeń: od dziś do końca 'weeks_ahead' tygodni, ograniczone końcem roku
szkolnego. Weekendy oraz dni wolne z harmonogramu roku są pomijane.

Lekcje z podziałem na grupy (markery "1. Grupa"/"grupa 2" w komórce planu)
są filtrowane: dziecko widzi tylko lekcje swojej grupy (pole 'group'
w config/plan_lekcji.json). Lekcje bez numeru grupy (wspólne, "chętni")
są pokazywane zawsze.
"""

import base64
import re
from datetime import date, timedelta
from typing import Any

from .config import app_config, harmonogram, subject_names

DAY_NAMES = ["Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek"]

# "1. Grupa" / "1.Grupa" (cyfra przed) albo "grupa 2" / "grupa 2 WF" (cyfra po)
GROUP_NO_RE = re.compile(r"(?i)(?:(\d+)\.?\s*grupa|grupa\s*(\d+))")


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


def lesson_group_no(lesson: dict[str, Any]) -> int | None:
    """Numer grupy lekcji z markera ('1. Grupa' / 'grupa 2' -> 1 / 2).

    Zwraca None, gdy lekcja nie ma numeru grupy (lekcja wspólna, "chętni",
    marker bez cyfry) - taką lekcję widzą wszystkie dzieci.
    """
    g = lesson.get("group")
    if not g:
        return None
    m = GROUP_NO_RE.search(str(g))
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def kid_lessons(grid: dict[str, Any], kid: dict[str, Any]) -> list[dict[str, Any]]:
    """Lekcje siatki klasy widoczne dla danego dziecka.

    Przy podziale na grupy pokazywana jest tylko lekcja grupy dziecka
    (kid['group']); druga grupa jest pomijana. Gdy dziecko nie ma
    skonfigurowanej grupy, pokazywane są wszystkie lekcje.
    """
    kid_group = kid.get("group")
    out: list[dict[str, Any]] = []
    for lesson in grid.get("lessons", []):
        g = lesson_group_no(lesson)
        if g is not None and kid_group is not None and g != kid_group:
            continue
        out.append(lesson)
    return out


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
        for lesson in kid_lessons(grid, kid):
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
            todays = [l for l in kid_lessons(grid, kid) if l["day"] == di]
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
