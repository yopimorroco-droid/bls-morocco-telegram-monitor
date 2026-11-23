"""Parser and branded French channel message designer for forwarded BLS alerts."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from bls_monitor.models import MoroccoCenter
from bls_monitor.telegram_client import format_morocco_time

_CENTER_PATTERNS: tuple[tuple[MoroccoCenter, tuple[str, ...]], ...] = (
    (MoroccoCenter.CASABLANCA, ("casablanca", "casa", "الدار البيضاء", "كازا")),
    (MoroccoCenter.RABAT, ("rabat", "الرباط")),
    (MoroccoCenter.TANGIER, ("tangier", "tanger", "طنجة")),
    (MoroccoCenter.TETOUAN, ("tetouan", "tétouan", "تطوان")),
    (MoroccoCenter.NADOR, ("nador", "الناظور", "الناضور")),
    (MoroccoCenter.AGADIR, ("agadir", "أكادير", "اكادير")),
)

_DATE_REGEX = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{2}[/-]\d{2}[/-]\d{4}|\d{2}\.\d{2}\.\d{4})\b"
)
_PROMO_HANDLE_REGEX = re.compile(r"(?<!\w)@[A-Za-z0-9_]{4,}\b")
_TG_LINK_REGEX = re.compile(r"https?://(?:t\.me|telegram\.me)/\S+", re.IGNORECASE)

_CLOSED_KEYWORDS = (
    "fermé",
    "ferme",
    "fermés",
    "complet",
    "indisponible",
    "aucun rendez-vous",
    "pas de rendez-vous",
    "no slots",
    "no appointment",
    "slots closed",
    "closed",
    "مغلق",
    "غير متوفر",
)

_OPEN_KEYWORDS = (
    "disponible",
    "ouvert",
    "ouverts",
    "rdv",
    "rendez-vous",
    "available",
    "open",
    "slot",
    "slots",
    "متاح",
    "مفتوح",
    "مواعيد",
)


@dataclass(frozen=True)
class ParsedMessage:
    """Structured BLS fields extracted from a forwarded or typed message."""

    centers: list[MoroccoCenter]
    visa_type: str | None
    visa_subtype: str | None
    category: str | None
    dates: list[str]
    is_closed: bool
    is_availability_update: bool
    cleaned_text: str


def clean_forwarded_text(raw_text: str) -> str:
    """Strip third-party Telegram handles and invite links while preserving useful alert text."""
    text = _TG_LINK_REGEX.sub("", raw_text)
    text = _PROMO_HANDLE_REGEX.sub("", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned_lines: list[str] = []
    for line in lines:
        if not line:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue
        # Drop pure separator or promo-only lines left empty after stripping links/handles
        if re.fullmatch(r"[\W_]+", line) and not any(ch.isalnum() for ch in line):
            continue
        cleaned_lines.append(line)
    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()
    return "\n".join(cleaned_lines).strip()


def parse_bls_message(raw_text: str) -> ParsedMessage:
    """Extract Morocco centers, visa details, dates, and status from freeform alert text."""
    lower = raw_text.lower()

    centers: list[MoroccoCenter] = []
    for center, tokens in _CENTER_PATTERNS:
        for token in tokens:
            if token.isascii():
                if re.search(rf"(?<![a-z]){re.escape(token)}(?![a-z])", lower):
                    centers.append(center)
                    break
            elif token in raw_text:
                centers.append(center)
                break

    visa_type: str | None = None
    if "national" in lower or "وطنية" in raw_text:
        visa_type = "National"
    elif "schengen" in lower or "شنغن" in raw_text:
        visa_type = "Schengen"

    visa_subtype: str | None = None
    if any(k in lower for k in ("tourisme", "tourism", "touriste", "سياحة")):
        visa_subtype = "Tourisme"
    elif any(k in lower for k in ("étudiant", "etudiant", "étude", "etude", "study", "student", "دراسة")):
        visa_subtype = "Étudiant"
    elif any(k in lower for k in ("regroupement", "familial", "famille", "family", "تجمع عائلي")):
        visa_subtype = "Regroupement Familial"
    elif any(k in lower for k in ("travail", "work", "عمل")):
        visa_subtype = "Travail"
    elif any(k in lower for k in ("affaires", "business", "أعمال")):
        visa_subtype = "Affaires"

    category: str | None = None
    if "prime time" in lower or "primetime" in lower:
        category = "Prime Time"
    elif "vip" in lower or "premium" in lower:
        category = "VIP / Premium"
    elif "normal" in lower or "standard" in lower:
        category = "Normal"

    seen_dates: list[str] = []
    for match in _DATE_REGEX.findall(raw_text):
        if match not in seen_dates:
            seen_dates.append(match)

    is_closed = any(k in lower or k in raw_text for k in _CLOSED_KEYWORDS)
    is_open = any(k in lower or k in raw_text for k in _OPEN_KEYWORDS)
    is_availability_update = bool(centers or seen_dates or is_closed or is_open)

    cleaned = clean_forwarded_text(raw_text)
    return ParsedMessage(
        centers=centers,
        visa_type=visa_type,
        visa_subtype=visa_subtype,
        category=category,
        dates=seen_dates[:15],
        is_closed=is_closed,
        is_availability_update=is_availability_update,
        cleaned_text=cleaned,
    )


def format_redesigned_channel_post(
    raw_text: str,
    *,
    channel_title: str,
    channel_handle: str,
    booking_url: str,
    now: datetime | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Redesign a forwarded or admin message into a branded French BLS Morocco alert."""
    parsed = parse_bls_message(raw_text)
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    lines: list[str] = [
        f"🚨 <b>{html.escape(channel_title)}</b> 🚨",
        "",
    ]

    if parsed.is_closed:
        lines.append("🔴 <b>RENDEZ-VOUS FERMÉS / COMPLETS</b>")
    elif parsed.is_availability_update:
        lines.append("🟢 <b>RENDEZ-VOUS DISPONIBLES</b>")
    else:
        lines.append("📢 <b>INFORMATION BLS MAROC</b>")

    has_structured = bool(
        parsed.centers or parsed.visa_type or parsed.visa_subtype or parsed.category or parsed.dates
    )
    if has_structured:
        lines.append("")
        if parsed.centers:
            center_label = "Centre" if len(parsed.centers) == 1 else "Centres"
            center_names = ", ".join(c.value for c in parsed.centers)
            lines.append(f"📍 <b>{center_label} :</b> {html.escape(center_names)}")
        if parsed.visa_type or parsed.visa_subtype:
            parts = [p for p in (parsed.visa_type, parsed.visa_subtype) if p]
            lines.append(f"🛂 <b>Visa :</b> {html.escape(' — '.join(parts))}")
        if parsed.category:
            lines.append(f"🏷️ <b>Catégorie :</b> {html.escape(parsed.category)}")
        if parsed.dates:
            lines.append("📅 <b>Dates détectées :</b>")
            for date_str in parsed.dates:
                lines.append(f"  • <code>{html.escape(date_str)}</code>")

    if parsed.cleaned_text:
        snippet = parsed.cleaned_text[:1800]
        if len(parsed.cleaned_text) > 1800:
            snippet += "…"
        lines.append("")
        lines.append("💬 <b>Détails :</b>")
        lines.append(html.escape(snippet))

    lines.append("")
    lines.append(f"🕒 <b>Heure :</b> {html.escape(format_morocco_time(timestamp))}")

    clean_url = (booking_url or "").strip()
    if clean_url:
        lines.append(f"🔗 <b>Portail officiel :</b> {html.escape(clean_url)}")

    clean_handle = (channel_handle or "").strip()
    if clean_handle:
        lines.append("")
        lines.append(f"📢 <b>Rejoignez-nous :</b> {html.escape(clean_handle)}")

    reply_markup: dict[str, Any] | None = None
    if clean_url.startswith(("https://", "http://")):
        reply_markup = {
            "inline_keyboard": [
                [{"text": "📅 Réserver sur BLS Officiel", "url": clean_url}]
            ]
        }

    return "\n".join(lines), reply_markup
