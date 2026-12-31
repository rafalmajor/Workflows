# plan-lekcji — workflow aktualizacji planu lekcji (SP 56 Szczecin)

Automatyczny workflow na **Mistral Workflows**: codziennie sprawdza, czy na stronie
szkoły ([sp56szczecin.pl](https://sp56szczecin.pl/plan-lekcji/)) pojawił się nowy PDF
z planem lekcji. Gdy plan się zmieni:

1. znajduje najnowszy PDF (WordPress REST API / podstrona planu),
2. pobiera go i porównuje hash z ostatnim zapisanym,
3. kroi PDF po klasach (aSc Plan Lekcji) i odczytuje lekcje (dzień × godzina),
4. waliduje dane (brakujące klasy, mało lekcji, złe kolumny → alarm),
5. rozkłada plan na konkretne daty od **bieżącego tygodnia** do 8 tygodni w przód,
   pomijając weekendy i dni wolne z `config/harmonogram.json`,
6. filtruje lekcje z podziałem na grupy — dziecko widzi tylko swoją grupę
   (pole `group` w `config/plan_lekcji.json`),
7. usuwa swoje wcześniejsze zdarzenia w oknie i tworzy nowe w Google Calendar
   (osobne kalendarze dzieci; historia przed oknem zostaje nietknięta),
8. zapisuje stan (hash, URL, koniec okna) jako marker w kalendarzach,
9. wysyła mail z PDF-em, linkami do kalendarzy i zestawieniem lekcji
   **dzień po dniu** na bieżący tydzień.

Każdy błąd (strona niedostępna, PDF nieparsowalny, błąd kalendarza, brak walidacji)
kończy się mailem alarmowym, a wykonanie jest powtórzone przy kolejnym uruchomieniu.

## Struktura

```
plan-lekcji/
├── Dockerfile              # obraz workera (CMD: python -m worker.entrypoints.worker)
├── pyproject.toml
├── config/
│   ├── plan_lekcji.json    # dzieci, klasy, grupy, kalendarze, odbiorcy, okno tygodni
│   ├── harmonogram.json    # rok szkolny: święta, ferie, dni dyrektorskie
│   └── przedmioty.json     # mapowanie skrótów przedmiotów na pełne nazwy
└── src/worker/
    ├── entrypoints/worker.py
    └── workflows/plan_lekcji/
        ├── workflow.py     # definicja workflow (plan-lekcji-update)
        ├── activities.py    # aktywności: fetch, parse, calendar, mail
        ├── discovery.py    # znajdź aktualny PDF na stronie szkoły
        ├── pdf_parser.py    # aSc Plan Lekcji → siatka dzień × godzina
        ├── planner.py      # siatka → zdarzenia na konkretne daty (+ filtr grup)
        ├── calendar.py     # Google Calendar przez konto serwisowe
        ├── mailer.py       # Gmail SMTP
        └── config.py       # konfiguracja + sekrety ze środowiska
```

## Wejście workflow (`plan-lekcji-update`)

```json
{}                    // zwykły przebieg
{"force": true}       // aktualizacja nawet bez zmiany PDF
{"dry_run": true}     // analiza bez zmian w kalendarzach
{"debug": true}       // dane diagnostyczne parsowania
{"purge": true}       // kasowanie wszystkich zdarzeń od wczoraj (poza markerami stanu)
```

## Grupy

Dzieci mogą mieć przypisaną grupę (pole `group` w `config/plan_lekcji.json`).
Lekcje z podziałem na grupy (markery „1. Grupa" / „grupa 2" w komórce planu)
trafiają do kalendarza i zestawienia tylko wtedy, gdy numer grupy lekcji
zgadza się z grupą dziecka. Lekcje wspólne (bez markera) i oznaczone
„chętni" są pokazywane zawsze. Gdy dziecko nie ma skonfigurowanej grupy,
pokazywane są wszystkie lekcje.

## Sekrety (Mistral Studio → Secrets, potem dowiązane do deploymentu)

| Zmienna | Zawartość |
| --- | --- |
| `GOOGLE_SA_JSON` | pełny JSON klucza konta serwisowego Google (Calendar API) |
| `GMAIL_USER` | konto Gmail, z którego wysyłane są maile |
| `GMAIL_APP_PASSWORD` | hasło aplikacji Gmail (włączone 2FA) |

Konta serwisowego nie da się użyć do Gmaila — do wysyłki maili potrzebne jest
hasło aplikacji. Konto serwisowe musi mieć udostępnione oba kalendarze dzieci
(prawo „Wprowadzanie zmian do wydarzeń”).

## Uruchomienie lokalne

```bash
pip install -e .
export GOOGLE_SA_JSON='...' GMAIL_USER='...' GMAIL_APP_PASSWORD='...'
python -m worker.entrypoints.worker
```

## Deployment

Deployment budowany jest z tego repozytorium (Mistral GitHub App):

- `build_directory`: `.`
- `dockerfile_path`: `Dockerfile`
- `revision`: `main`

Harmonogram (codziennie 06:30 Europe/Warsaw) ustawiany jest w Mistral Studio
lub przez API schedule.
