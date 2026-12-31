"""Workflow: automatyczna aktualizacja planu lekcji (SP 56 Szczecin).

Uruchamiany codziennie z harmonogramu lub ręcznie. Gdy PDF na stronie szkoły
zmieni się (hash), plan jest parsowany i rozkładany na kalendarze Google dzieci
od bieżącego tygodnia (wydarzenia historyczne zostają nietknięte), a na koniec
wysyłany jest mail z PDF-em, linkami do kalendarzy i zestawieniem lekcji
dzień po dniu. Każdy błąd kończy się mailem alarmowym.

Wejście (opcjonalne, JSON):
  {"force": true}   - aktualizacja nawet gdy PDF się nie zmienił
  {"dry_run": true} - tylko analiza, bez zmian w kalendarzach i maila
  {"debug": true}   - zwraca dane diagnostyczne parsowania (bez zmian)
"""

import json
from datetime import date, timedelta
from typing import Any

import mistralai.workflows as workflows
from mistralai.workflows import workflow
from pydantic import BaseModel


class PlanLekcjiInput(BaseModel):
    force: bool = False
    dry_run: bool = False
    debug: bool = False
    purge: bool = False


@workflows.workflow.define(name="plan-lekcji-update")
class PlanLekcjiWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, input: PlanLekcjiInput) -> dict[str, Any]:
        # Import aktywności musi być leniwy: sandbox determinizmu Temporala
        # blokuje łańcuch importów z httpx/google na poziomie modułu workflow.
        with workflow.unsafe.imports_passed_through():
            from .activities import (
                build_plan,
                fetch_plan_pdf,
                find_plan_url,
                load_config,
                load_state,
                parse_plan_pdf,
                purge_calendars,
                save_state,
                send_alarm_email,
                send_summary_email,
                update_calendars,
            )

        ctx: dict[str, Any] = {}
        try:
            if input.purge:
                # kasowanie wszystkich zdarzen (oprocz markerow stanu) od wczoraj
                stats = await purge_calendars()
                return {"status": "wyczyszczono", "purge": stats}

            cfg = await load_config()
            classes = [kid["class_id"] for kid in cfg["kids"]]

            # stan (hash ostatniego PDF, koniec okna)
            state = await load_state()
            ctx["last_pdf_url"] = state.get("pdf_url")
            ctx["last_window_end"] = state.get("window_end")

            # znajdź i pobierz aktualny PDF
            info = await find_plan_url(fallback_url=state.get("pdf_url"))
            ctx["pdf_url"] = info["url"]
            pdf = await fetch_plan_pdf(info["url"])
            ctx["pdf_sha256"] = pdf["sha256"][:16] + "..."

            # parsowanie + walidacja
            parsed = await parse_plan_pdf(pdf["pdf_b64"], classes, debug=input.debug)
            ctx["classes_parsed"] = {
                cid: g.get("lesson_count") for cid, g in parsed["grids"].items()
            }
            if parsed["warnings"]:
                ctx["warnings"] = parsed["warnings"]

            if input.debug:
                grids_dbg: dict[str, Any] = {}
                parse_errors = False
                for cid, g in parsed["grids"].items():
                    if "error" in g or "debug_words" in g:
                        parse_errors = True
                        grids_dbg[cid] = g
                    else:
                        grids_dbg[cid] = {
                            "lesson_count": len(g["lessons"]),
                            "rows": g["rows"],
                            "lessons_sample": g["lessons"][:12],
                            "generated": g.get("generated"),
                        }
                if parse_errors:
                    return {"debug": grids_dbg, "warnings": parsed["warnings"]}
                plan = await build_plan(parsed["grids"])
                return {
                    "debug": grids_dbg,
                    "warnings": parsed["warnings"],
                    "window": plan["window"],
                    "event_counts": {k: len(v) for k, v in plan["events"].items()},
                    "summary": plan["summary"],
                }

            # rozłożenie na daty
            plan = await build_plan(parsed["grids"])
            ctx["window"] = plan["window"]

            changed = input.force or state.get("pdf_hash") != pdf["sha256"]
            window_end = date.fromisoformat(plan["window"]["end"])
            margin_end = window_end - timedelta(days=7)
            needs_refresh = (
                not state.get("window_end")
                or date.fromisoformat(state["window_end"]) < margin_end
            )

            if not changed and not needs_refresh:
                return {
                    "status": "bez_zmian",
                    "pdf_url": info["url"],
                    "pdf_sha256": pdf["sha256"],
                    "window_end": plan["window"]["end"],
                }

            if input.dry_run:
                return {
                    "status": "dry_run",
                    "zmiana_planu": changed,
                    "odswiezenie_okna": needs_refresh,
                    "window": plan["window"],
                    "event_counts": {k: len(v) for k, v in plan["events"].items()},
                    "sample_events": {
                        k: v[:5] for k, v in plan["events"].items()
                    },
                    "summary": plan["summary"],
                    "warnings": parsed["warnings"],
                }

            # aktualizacja kalendarzy od bieżącego tygodnia
            stats = await update_calendars(plan["events"], plan["window"])
            ctx["calendar_stats"] = stats

            # stan zapisujemy dopiero po udanej aktualizacji
            await save_state(pdf["sha256"], info["url"], plan["window"]["end"])

            if changed:
                await send_summary_email(
                    pdf["pdf_b64"], info, plan["summary"], stats
                )

            return {
                "status": "zaktualizowano" if changed else "odswiezono_okno",
                "pdf_url": info["url"],
                "pdf_sha256": pdf["sha256"],
                "window": plan["window"],
                "calendar_stats": stats,
                "warnings": parsed["warnings"],
            }
        except Exception as e:  # noqa: BLE001
            try:
                await send_alarm_email(
                    f"{type(e).__name__}: {e}\n\nKontekst: "
                    f"{json.dumps(ctx, ensure_ascii=False, default=str)}"
                )
            except Exception:  # noqa: BLE001 - nie maskuj oryginalnego błędu
                pass
            raise
