"""Konfiguracja workflow: pliki JSON + sekrety ze zmiennych środowiskowych."""

import json
import os
from pathlib import Path
from typing import Any


def config_dir() -> Path:
    """Katalog z plikami konfiguracyjnymi JSON."""
    env = os.environ.get("PLAN_LEKCJI_CONFIG_DIR")
    if env:
        d = Path(env)
        if not d.is_dir():
            raise FileNotFoundError(f"PLAN_LEKCJI_CONFIG_DIR nie istnieje: {env}")
        return d
    for candidate in (Path.cwd() / "config", Path("/app/config")):
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(
        "Nie znaleziono katalogu 'config' (ustaw PLAN_LEKCJI_CONFIG_DIR)"
    )


def load_json(name: str) -> dict[str, Any]:
    with open(config_dir() / name, encoding="utf-8") as f:
        return json.load(f)


def app_config() -> dict[str, Any]:
    return load_json("plan_lekcji.json")


def harmonogram() -> dict[str, Any]:
    return load_json("harmonogram.json")


def subject_names() -> dict[str, str]:
    return load_json("przedmioty.json")


def google_sa_info() -> dict[str, Any]:
    """Klucz konta serwisowego Google (sekret GOOGLE_SA_JSON)."""
    raw = os.environ.get("GOOGLE_SA_JSON")
    if not raw:
        raise RuntimeError(
            "Brak zmiennej GOOGLE_SA_JSON - dodaj w Mistral Studio sekret z kluczem "
            "konta serwisowego Google i podepnij go do deploymentu."
        )
    return json.loads(raw)


def gmail_credentials() -> tuple[str, str]:
    """Login i hasło aplikacji Gmail (sekrety GMAIL_USER, GMAIL_APP_PASSWORD)."""
    user = os.environ.get("GMAIL_USER", "")
    password = os.environ.get("GMAIL_APP_PASSWORD", "")
    if not user or not password:
        raise RuntimeError(
            "Brak GMAIL_USER / GMAIL_APP_PASSWORD - dodaj sekrety w Mistral Studio "
            "i podepnij je do deploymentu."
        )
    return user, password
