"""Parsowanie PDF planu lekcji wygenerowanego przez aSc Plan Lekcji.

Układ strony (jedna klasa na stronę):
- nagłówek: szkoła, wychowawca, data wygenerowania;
- tabela: kolumny = dni (Pn..Pi), wiersze = godziny lekcyjne z czasami po lewej;
- komórka: skrót przedmiotu / nauczyciel / sala / ewent. grupa;
- na dole strony (w okolicy kolumny godzin) wydrukowany symbol klasy, np. "1a".

Parsowanie oparte jest na współrzędnych słów (pdfplumber), więc kolejność
tekstu w strumieniu PDF nie ma znaczenia.
"""

import re
from datetime import date
from io import BytesIO
from typing import Any

DAYS = ["Pn", "Wt", "Śr", "Czw", "Pi"]
CLASS_RE = re.compile(r"^\d[a-z]$")
TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")
NUM_RE = re.compile(r"^\d{1,2}$")
ROOM_RE = re.compile(r"^(?:\d{1,2}[AB]|SG|SP|ST|SDS|BAS|FIT|PK|SGW)$")
GROUP_WORD_RE = re.compile(r"(?i)grupa|chętni")
GROUP_SUBJ_RE = re.compile(r"(?i)^(?:\d\.\s*grupa|grupa\s*\d+)\s+(.+)$")
FLAG_D_RE = re.compile(r"^([A-Z]) D$")


class ParseError(ValueError):
    """PDF ma nieoczekiwaną strukturę."""


def parse_pdf(
    pdf_bytes: bytes, target_classes: list[str], debug: bool = False
) -> dict[str, Any]:
    """Zwraca siatki {symbol_klasy: strona} dla zadanych klas.

    W trybie debug błędy parsowania nie są rzucane: zamiast tego strona
    zwraca {"error": ..., "debug_words": [...]} - zrzut współrzędnych słów,
    żeby heurystyki można było dostroić do realnego PDF.
    """
    import pdfplumber  # lazy import, aby moduł dał się testować bez zależności

    targets = {c.lower() for c in target_classes}
    out: dict[str, Any] = {}
    first_words: list[dict] | None = None
    with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            words = page.extract_words()
            if first_words is None:
                first_words = words
            label = _find_class_label(words)
            if label is None or label not in targets or label in out:
                continue
            try:
                out[label] = _parse_page(words)
            except ParseError as e:
                if not debug:
                    raise
                out[label] = {"error": str(e), "debug_words": _dump_words(words)}
    missing = targets - set(out)
    if missing:
        if not debug:
            raise ParseError(
                f"Nie znaleziono w PDF stron klas: {', '.join(sorted(missing))}"
            )
        if first_words is not None:
            out["__strona1__"] = {
                "error": (
                    f"Brak stron klas: {', '.join(sorted(missing))}"
                    " - zrzut pierwszej strony PDF"
                ),
                "debug_words": _dump_words(first_words),
            }
    return out


def _dump_words(words: list[dict], limit: int = 220) -> list[dict]:
    """Zrzut diagnostyczny słów strony (tekst + współrzędne)."""
    return [
        {
            "t": w["text"],
            "x0": round(w["x0"], 1),
            "x1": round(w["x1"], 1),
            "top": round(w["top"], 1),
            "bot": round(w["bottom"], 1),
        }
        for w in words[:limit]
    ]


def _find_class_label(words: list[dict]) -> str | None:
    labels = [w for w in words if CLASS_RE.match(w["text"])]
    if not labels:
        return None
    # aSc drukuje symbol klasy na dole strony; przy wielu trafieniach bierz najniższy
    labels.sort(key=lambda w: w["top"])
    return labels[-1]["text"].lower()


def _nearest(values: list[float], x: float) -> int:
    best, best_d = 0, abs(values[0] - x)
    for i, v in enumerate(values):
        d = abs(v - x)
        if d < best_d:
            best, best_d = i, d
    return best


def _cluster_time_rows(times: list[dict]) -> list[dict[str, Any]]:
    """Grupuje słowa z czasami w wiersze godzin: [{top, start, end}]."""
    rows: list[dict[str, Any]] = []
    for w in sorted(times, key=lambda t: (t["top"], t["x0"])):
        if rows and abs(w["top"] - rows[-1]["top"]) <= 3:
            rows[-1]["times"].append(w)
        else:
            rows.append({"top": w["top"], "times": [w]})
    result = []
    for row in rows:
        ts = sorted(row["times"], key=lambda t: t["x0"])
        starts = [t["text"] for t in ts if TIME_RE.match(t["text"])]
        if not starts:
            continue
        start = starts[0]
        end = starts[-1] if len(starts) > 1 else starts[0]
        result.append(
            {
                "top": (row["top"] + ts[len(ts) // 2]["bottom"]) / 2,
                "no": len(result),
                "start": _norm_time(start),
                "end": _norm_time(end),
            }
        )
    return result


def _norm_time(t: str) -> str:
    h, m = t.split(":")
    return f"{int(h):02d}:{m}"


def _parse_page(words: list[dict]) -> dict[str, Any]:
    # 1. Kolumny dni
    day_centers: list[float] = []
    day_bottom = 0.0
    for d in DAYS:
        cands = [w for w in words if w["text"] == d]
        if not cands:
            raise ParseError(f"Brak nagłówka kolumny {d}")
        # nagłówek kolumny jest w najwyższym wierszu wystąpienia etykiety
        w = min(cands, key=lambda c: c["top"])
        day_centers.append((w["x0"] + w["x1"]) / 2)
        day_bottom = max(day_bottom, w["bottom"])

    # 2. Wiersze godzin
    time_words = [w for w in words if TIME_RE.match(w["text"])]
    rows = _cluster_time_rows(time_words)
    if len(rows) < 5:
        raise ParseError(f"Rozpoznano tylko {len(rows)} wierszy godzin")

    # 3. Przydział słów treści do komórek (dzień × godzina)
    cells: dict[tuple[int, int], list[dict]] = {}
    for w in words:
        t = w["text"]
        if w["text"] in DAYS or TIME_RE.match(t) or NUM_RE.match(t):
            continue
        if CLASS_RE.match(t):
            continue
        if w["top"] <= day_bottom:
            continue  # nagłówek strony
        di = _nearest(day_centers, (w["x0"] + w["x1"]) / 2)
        ri = _nearest([r["top"] for r in rows], (w["top"] + w["bottom"]) / 2)
        if not (0 <= ri < len(rows)):
            continue
        cells.setdefault((di, ri), []).append(w)

    # 4. Komórka -> lekcja
    lessons = []
    for (di, ri), ws in cells.items():
        lines = _cell_lines(ws)
        if not lines:
            continue
        lesson = _cell_lesson(lines)
        if not lesson:
            continue
        lesson["day"] = di
        lesson["hour_no"] = rows[ri]["no"]
        lesson["start"] = rows[ri]["start"]
        lesson["end"] = rows[ri]["end"]
        lessons.append(lesson)
    lessons.sort(key=lambda l: (l["day"], l["hour_no"]))
    return {"rows": rows, "lessons": lessons, "generated": _page_generated(words)}


def _cell_lines(ws: list[dict]) -> list[str]:
    """Słowa komórki zgrupowane w linie tekstowe (po współrzędnej y)."""
    lines: list[tuple[float, list[dict]]] = []
    for w in sorted(ws, key=lambda x: (x["top"], x["x0"])):
        if lines and abs(w["top"] - lines[-1][0]) <= 3:
            lines[-1][1].append(w)
        else:
            lines.append((w["top"], [w]))
    return [" ".join(x["text"] for x in sorted(lw, key=lambda x: x["x0"])) for _, lw in lines]


def _cell_lesson(lines: list[str]) -> dict[str, Any] | None:
    """Rozbiera linie komórki na przedmiot / nauczyciela / salę / grupę."""
    cleaned: list[str] = []
    groups: list[str] = []
    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            continue
        m = GROUP_SUBJ_RE.match(stripped)
        if m and m.group(1).strip():
            # np. "grupa 1 MAT" - grupa i przedmiot w jednej linii
            groups.append(stripped)
            cleaned.append(m.group(1).strip())
            continue
        if GROUP_WORD_RE.search(stripped) and len(stripped) <= 12:
            groups.append(stripped)  # "1. Grupa", "2. Grupa", "chętni"
            continue
        cleaned.append(stripped)

    # sala: szukana od końca komórki (kody sal: 47A, SG, SDS, BAS, ...)
    room_idx = None
    for i in range(len(cleaned) - 1, -1, -1):
        if ROOM_RE.match(cleaned[i]):
            room_idx = i
            break
    room = cleaned[room_idx] if room_idx is not None else None
    if room_idx is not None and room_idx >= 1:
        teacher = cleaned[room_idx - 1]
        subj_parts = cleaned[: room_idx - 1]
    elif room_idx is not None:
        teacher = None
        subj_parts = []
    else:
        teacher = None
        subj_parts = cleaned[:-1] if len(cleaned) > 1 else list(cleaned)

    # flaga "D" - w planach aSc oznacza kontynuację (druga godzina bloku)
    flag_d = False
    parts: list[str] = []
    for p in subj_parts:
        if p == "D":
            flag_d = True
            continue
        m = FLAG_D_RE.match(p)
        if m:
            parts.append(m.group(1))  # np. "G D" -> fragment "G" + flaga
            flag_d = True
            continue
        parts.append(p)

    title_code = _join_parts(parts)
    if title_code == "?":
        return None
    return {
        "title_code": title_code,
        "room": room,
        "teacher": teacher,
        "group": "; ".join(groups) if groups else None,
        "flag_d": flag_d,
        "raw": " | ".join(lines),
    }


def _join_parts(parts: list[str]) -> str:
    """Skleja fragmenty przedmiotu: 1-literowe fragmenty bez spacji (RPW+F=RPWF)."""
    if not parts:
        return "?"
    out = parts[0]
    for p in parts[1:]:
        if len(p) == 1 and p.isalpha():
            out += p
        else:
            out += " " + p
    return out


def _page_generated(words: list[dict]) -> str | None:
    """Data wygenerowania planu z nagłówka (jeśli jest)."""
    text = " ".join(w["text"] for w in words)
    m = re.search(r"wygenerowany:?\s*(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else None


def validate_grids(grids: dict[str, Any], min_lessons: int = 5) -> list[str]:
    """Walidacja odczytanych danych; zwraca listę ostrzeżeń, rzuca przy błędzie."""
    warnings: list[str] = []
    if not grids:
        raise ParseError("Nie odczytano żadnej klasy z PDF")
    for cid, grid in grids.items():
        lessons = grid["lessons"]
        if not lessons:
            raise ParseError(f"Klasa {cid}: nie odczytano żadnej lekcji")
        if len(lessons) < min_lessons:
            raise ParseError(
                f"Klasa {cid}: podejrzanie mało lekcji ({len(lessons)}) - możliwy błąd parsowania"
            )
        days = {l["day"] for l in lessons}
        bad_days = [d for d in days if not 0 <= d <= 4]
        if bad_days:
            raise ParseError(f"Klasa {cid}: lekcje poza zakresiem dni {bad_days}")
        for l in lessons:
            if not l["start"] or not l["end"]:
                raise ParseError(f"Klasa {cid}: lekcja bez godzin: {l}")
        if not grid["rows"] or grid["rows"][0]["start"] > "09:00":
            warnings.append(f"Klasa {cid}: nietypowa pierwsza godzina lekcyjna")
    return warnings


def today_iso() -> str:
    return date.today().isoformat()
