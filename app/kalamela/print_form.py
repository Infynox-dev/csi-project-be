"""Registration form PDF. WeasyPrint, not the Tailwind page."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from app.common.datetime_utils import now_ist

_TEMPLATE_DIR = Path(__file__).parent / "templates"
_env = Environment(
    loader=FileSystemLoader(_TEMPLATE_DIR),
    autoescape=select_autoescape(["html"]),
)


def registration_pdf_filename(district_name: str | None) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", (district_name or "district").strip()).strip("-").lower()
    return f"{slug or 'district'}-kalamela-registration.pdf"


def _format_date(value) -> str:
    if not value:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y")
    if isinstance(value, date):
        return value.strftime("%d %b %Y")
    text = str(value).strip()
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    return parsed.strftime("%d %b %Y")


def _money(value) -> str:
    if value is None or value == "":
        return "0"
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}"


def _chest(row: dict) -> str:
    return str(row.get("participant_chest_number") or row.get("chest_number") or "")


def _individual_events(raw) -> list[dict]:
    events = []
    for name, people in (raw or {}).items():
        rows = people if isinstance(people, list) else []
        events.append({
            "name": name,
            "participants": [
                {
                    "name": row.get("participant_name") or row.get("name") or "",
                    "chest_number": _chest(row),
                    "unit": row.get("participant_unit") or "",
                }
                for row in rows
            ],
        })
    return events


def _group_events(raw) -> list[dict]:
    events = []
    for name, units in (raw or {}).items():
        teams = []
        if isinstance(units, dict):
            for unit_name, members in units.items():
                rows = members if isinstance(members, list) else []
                teams.append({
                    "unit_name": unit_name,
                    "chest_number": _chest(rows[0]) if rows else "",
                    "members": [
                        {"name": row.get("participant_name") or row.get("name") or "", "chest_number": _chest(row)}
                        for row in rows
                    ],
                })
        events.append({"name": name, "teams": teams})
    return events


def render_registration_pdf(data: dict) -> bytes:
    payment = data.get("payment") or {}
    html = _env.get_template("registration_form.html").render(
        district_name=data.get("district_name") or "",
        payment_date=_format_date(payment.get("created_on") or data.get("payment_date")),
        total_paid=_money(data.get("total_amount_to_pay", data.get("total_amount_paid"))),
        individual_events=_individual_events(data.get("individual_event_participations")),
        group_events=_group_events(data.get("group_event_participations")),
        generated_on=now_ist().strftime("%d %b %Y, %I:%M %p"),
    )
    return HTML(string=html, base_url=str(_TEMPLATE_DIR)).write_pdf()
