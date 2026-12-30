"""Wysyłka maila przez Gmail SMTP (hasło aplikacji)."""

import asyncio
import smtplib
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any

from .config import app_config, gmail_credentials

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def _send_sync(
    subject: str,
    body: str,
    to: list[str],
    pdf_bytes: bytes | None = None,
    pdf_name: str = "plan-lekcji.pdf",
) -> None:
    user, password = gmail_credentials()
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(body)
    if pdf_bytes:
        msg.add_attachment(
            pdf_bytes,
            maintype="application",
            subtype="pdf",
            filename=pdf_name,
        )
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=60) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)


async def send_email(
    subject: str,
    body: str,
    pdf_bytes: bytes | None = None,
    pdf_name: str = "plan-lekcji.pdf",
) -> None:
    """Wysyła maila do odbiorców z konfiguracji (SMTP Gmail, wątek)."""
    to = app_config()["recipients"]
    await asyncio.to_thread(_send_sync, subject, body, to, pdf_bytes, pdf_name)


async def send_summary(
    info: dict[str, Any],
    summary_text: str,
    stats: dict[str, Any],
    pdf_bytes: bytes | None,
) -> None:
    """Mail po udanej aktualizacji planu."""
    from .planner import calendar_link

    cfg = app_config()
    lines = [
        "Plan lekcji został zaktualizowany w kalendarzach Google.",
        "",
        f"Źródło: {info['url']}",
        "",
        "Zestawienie lekcji na bieżący tydzień (dzień po dniu):",
        summary_text,
        "",
        "Kalendarze:",
    ]
    for kid in cfg["kids"]:
        lines.append(f"  {kid['name']}: {calendar_link(kid['calendar_id'])}")
    if stats:
        lines.append("")
        lines.append(
            "Zdarzenia w kalendarzach: "
            + ", ".join(f"{k}: {v.get('created', 0)}" for k, v in stats.items())
        )
    await send_email(
        subject="[Plan lekcji] Nowy plan zaktualizowany",
        body="\n".join(lines),
        pdf_bytes=pdf_bytes,
        pdf_name="plan-lekcji.pdf",
    )


async def send_alarm(error_text: str) -> None:
    """Mail alarmowy, gdy workflow natrafił na problem."""
    await send_email(
        subject="[Plan lekcji] BLAD - workflow nie ukonczyl sie",
        body=(
            "Workflow aktualizacji planu lekcji zatrzymał się na błędzie.\n"
            "Wykonanie zostanie automatycznie powtórzone przy kolejnym uruchomieniu.\n\n"
            f"Szczegóły:\n{error_text}\n"
        ),
    )
