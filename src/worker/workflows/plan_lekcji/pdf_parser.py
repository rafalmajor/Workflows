"""Parsowanie PDF planu lekcji wygenerowanego przez aSc Plan Lekcji.

Układ strony (jedna klasa na stronę), zweryfikowany na realnym PDF SP 56:

- nagłówek: symbol klasy (duża czcionka, np. "1d"), wychowawca, nazwa szkoły;
- wiersz numerów godzin 0..11 (top ~78) i pod nim wiersz czasów
  "7:10 - 7:55  8:00 - 8:45 ..." (top ~99) - to NAGŁÓWKI KOLUMN,
  każda para czasów definiuje jedną kolumnę (godzinę lekcyjną);
- dni tygodnia (Pn, Wt, Sr, Czw, Pi) to WIERSZE - etykiety w lewej kolumnie,
  w równych odstępach ~91pt; strefa dnia zaczyna się ok. 35pt nad
  etykietą następnego dnia;
- komórka (dzien x godzina) może zawierać NAKŁADAJĄCE SIĘ lekcje
  (grupa 1 / grupa 2 / chętni) - rozdzielane markerami grup;
  ostatnia linia lekcji to zwykle "sala Nauczyciel";
- samodzielna linia "D" oznacza kontynuację bloku (druga godzina).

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
ROOM_RE = re.compile(r"^(?:\d{1,2}[AB]|SG|SP|ST|SDS|BAS|FIT|PK|SGW)$")
GROUP_LINE_RE = re.compile(r"(?i)^(?:\d\.\s*grupa|grupa\s*\d+|chętni)$")
GROUP_SUBJ_RE = re.compile(r"(?i)^(?:\d\.\s*grupa|grupa\s*\d+)\s+(.+)$")
FLAG_D_RE = re.compile(r"^([A-Z]+)\s+D$")

# Odległość między początkiem strefy dnia a górną krawędzią etykiety dnia.
DAY_ZONE_OFFSET = 35.0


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


def _dump_words(words: list[dict], limit: int = 600) -> list[dict]:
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
    """Symbol klasy: słowo typu "1d" z największą czcionką na stronie."""
    labels = [w for w in words if CLASS_RE.match(w["text"])]
    if not labels:
        return None
    best = max(labels, key=lambda w: (w["bottom"] - w["top"], -w["top"]))
    return best["text"].lower()


def _norm_time(t: str) -> str:
    h, m = t.split(":")
    return f"{int(h):02d}:{m}"


def _time_header(words: list[dict]) -> list[dict[str, Any]]:
    """Kolumny godzin z wiersza nagłówkowego z czasami.

    Zwraca listę kolumn: [{"center", "x0", "x1", "start", "end"}],
    uporządkowaną od lewej (godzina 0, 1, ...).
    """
    times = [w for w in words if TIME_RE.match(w["text"])]
    # klastrowanie po współrzędnej top
    rows: list[list[dict]] = []
    for w in sorted(times, key=lambda t: (t["top"], t["x0"])):
        if rows and abs(w["top"] - rows[-1][0]["top"]) <= 3:
            rows[-1].append(w)
        else:
            rows.append([w])
    header = max(rows, key=len, default=[])
    if len(header) < 10:
        raise ParseError(
            f"Wiersz nagłówkowy godzin: znaleziono tylko {len(header)} czasów"
        )
    header.sort(key=lambda w: w["x0"])
    cols: list[dict[str, Any]] = []
    for i in range(0, len(header) - 1, 2):
        a, b = header[i], header[i + 1]
        cols.append(
            {
                "center": (a["x0"] + b["x1"]) / 2,
                "x0": a["x0"],
                "x1": b["x1"],
                "start": _norm_time(a["text"]),
                "end": _norm_time(b["text"]),
            }
        )
    if len(cols) < 5:
        raise ParseError(f"Rozpoznano tylko {len(cols)} kolumn godzin")
    return cols


def _day_labels(words: list[dict], below: float) -> list[dict]:
    """Etykiety dni z lewej kolumny, od góry: Pn, Wt, Śr, Czw, Pi."""
    labels = [
        w
        for w in words
        if w["text"] in DAYS and w["top"] > below and w["x0"] < 100
    ]
    labels.sort(key=lambda w: w["top"])
    if len(labels) < len(DAYS):
        raise ParseError(
            f"Znaleziono tylko {len(labels)} etykiet dni (oczekiwano {len(DAYS)})"
        )
    return labels[: len(DAYS)]


def _day_zones(labels: list[dict], first_start: float) -> list[dict[str, Any]]:
    """Strefy pionowe dni: [{day, start, end}]."""
    starts = [max(first_start, labels[0]["top"] - DAY_ZONE_OFFSET)]
    for lab in labels[1:]:
        starts.append(lab["top"] - DAY_ZONE_OFFSET)
    spacing = (labels[-1]["top"] - labels[0]["top"]) / (len(labels) - 1)
    ends = starts[1:] + [starts[-1] + spacing]
    zones = []
    for i, lab in enumerate(labels):
        zones.append(
            {
                "day": DAYS.index(lab["text"]),
                "label": lab["text"],
                "start": starts[i],
                "end": ends[i],
            }
        )
    return zones


def _parse_page(words: list[dict]) -> dict[str, Any]:
    cols = _time_header(words)
    header_bottom = max(
        (w["bottom"] for w in words if TIME_RE.match(w["text"])), default=0.0
    )
    labels = _day_labels(words, header_bottom)
    zones = _day_zones(labels, header_bottom)
    if len(zones) != len(labels):
        raise ParseError("Nie udało się wyznaczyć stref dni")

    left_edge = cols[0]["x0"] - 10
    right_edge = cols[-1]["x1"] + 10

    cells: dict[tuple[int, int], list[dict]] = {}
    for w in words:
        if w["x1"] < left_edge or w["x0"] > right_edge:
            continue  # etykiety dni, marginesy, stopka poza tabela
        if TIME_RE.match(w["text"]):
            continue
        mid_y = (w["top"] + w["bottom"]) / 2
        if mid_y < zones[0]["start"] or mid_y >= zones[-1]["end"]:
            continue  # nagłówek strony, numery godzin, stopka
        zone = next(z for z in zones if z["start"] <= mid_y < z["end"])
        mid_x = (w["x0"] + w["x1"]) / 2
        ci = min(
            range(len(cols)), key=lambda i: abs(cols[i]["center"] - mid_x)
        )
        cells.setdefault((zone["day"], ci), []).append(w)

    lessons = []
    for (day, ci), ws in cells.items():
        for lesson in _cell_lessons(_cell_lines(ws)):
            if lesson is None:
                continue
            lesson["day"] = day
            lesson["hour_no"] = ci
            lesson["start"] = cols[ci]["start"]
            lesson["end"] = cols[ci]["end"]
            lessons.append(lesson)
    lessons.sort(key=lambda l: (l["day"], l["hour_no"]))

    rows = [
        {"no": i, "start": c["start"], "end": c["end"]}
        for i, c in enumerate(cols)
    ]
    return {"rows": rows, "lessons": lessons, "generated": _page_generated(words)}


def _cell_lines(ws: list[dict]) -> list[str]:
    """Słowa komórki zgrupowane w linie tekstowe (po współrzędnej y)."""
    lines: list[tuple[float, list[dict]]] = []
    for w in sorted(ws, key=lambda x: (x["top"], x["x0"])):
        if lines and abs(w["top"] - lines[-1][0]) <= 4:
            lines[-1][1].append(w)
        else:
            lines.append((w["top"], [w]))
    return [
        " ".join(x["text"] for x in sorted(lw, key=lambda x: x["x0"]))
        for _, lw in lines
    ]


def _cell_lessons(lines: list[str]) -> list[dict[str, Any] | None]:
    """Dzieli linie komórki na lekcje (markery grup rozpoczynają nową lekcję)."""
    chunks: list[list[str]] = []
    cur: list[str] = []
    for ln in lines:
        if GROUP_LINE_RE.match(ln.strip()):
            if cur:
                chunks.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        chunks.append(cur)
    return [_chunk_lesson(ch) for ch in chunks]


def _chunk_lesson(lines: list[str]) -> dict[str, Any] | None:
    """Rozbiera linie jednej lekcji: grupa / przedmiot / sala / nauczyciel / D."""
    group = None
    body = list(lines)
    if body and GROUP_LINE_RE.match(body[0].strip()):
        group = body[0].strip()
        body = body[1:]
        if not body:
            return None
    # "grupa 1 MAT" - grupa i przedmiot w jednej linii
    for i, ln in enumerate(body):
        m = GROUP_SUBJ_RE.match(ln.strip())
        if m and m.group(1).strip():
            if group is None:
                group = ln.strip()
            body[i] = m.group(1).strip()
            break

    room = None
    teacher = None
    subj_lines = body
    if len(body) >= 1:
        tokens = body[-1].strip().split()
        room_i = next(
            (i for i in range(len(tokens) - 1, -1, -1)
            if ROOM_RE.match(tokens[i])),
            None,
        )
        if room_i is not None and len(body) >= 2:
            room = tokens[room_i]
            teacher = " ".join(t for i, t in enumerate(tokens) if i != room_i)
            subj_lines = body[:-1]
            if len(subj_lines) == 1 and subj_lines[0] == group:
                # cała komórka to była linia grupy - brak przedmiotu
                subj_lines = []

    flag_d = False
    if subj_lines and subj_lines[-1].strip() == "D":
        flag_d = True
        subj_lines = subj_lines[:-1]
    cleaned: list[str] = []
    for ln in subj_lines:
        m = FLAG_D_RE.match(ln.strip())
        if m:
            cleaned.append(m.group(1))
            flag_d = True
            continue
        cleaned.append(ln.strip())
    while cleaned and not cleaned[-1]:
        cleaned.pop()

    title_code = _join_parts(cleaned)
    if title_code == "?":
        return None
    return {
        "title_code": title_code,
        "room": room,
        "teacher": teacher or None,
        "group": group,
        "flag_d": flag_d,
        "raw": " | ".join(lines),
    }


def _join_parts(parts: list[str]) -> str:
    """Skleja linie przedmiotu; 1-literowe fragmenty bez spacji (RPW+F=RPWF)."""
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
        if "error" in grid:
            raise ParseError(f"Klasa {cid}: {grid['error']}")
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
