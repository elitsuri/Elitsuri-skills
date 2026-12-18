"""Hebrew follow-up messages for System Business leads.

One public function, :func:`followup_message`, turns a lead's status into a
short, polite Hebrew message. The copy rules are deliberate and fixed:

* no promised results or savings, and no pressure or urgency;
* every message offers one thing only — a short, free check call;
* every message carries the same opt-out line, verbatim;
* signed "System Business" only, never with a personal name;
* closed leads (``won`` / ``lost`` / ``do_not_contact``) get no message
  at all — asking for one is a programming error and raises ``ValueError``.
"""

from __future__ import annotations

from .core import Lead

__all__ = ["followup_message"]

#: Statuses that must never receive a follow-up message.
_BLOCKED_STATUSES = frozenset({"won", "lost", "do_not_contact"})

#: The opt-out line, included verbatim in every message.
_EXIT_LINE = 'אם לא רלוונטי, כתבו "לא" ואפסיק.'

#: Signature — the brand only, no personal name.
_SIGNATURE = "System Business"

#: Opening line per open status. ``{business}`` is either an empty string or
#: a short phrase naming the lead's business type (e.g. " עבור מספרה").
#: Every variant offers the same short, free check call and promises
#: nothing beyond the conversation itself.
_OPENINGS = {
    "new": (
        "שלום, רציתי להציע שיחת בדיקה חינם קצרה שבה נבחן יחד "
        "אם יש תהליך אחד שכדאי לפשט{business}."
    ),
    "contacted": (
        "שלום, תזכורת קצרה להודעה הקודמת: אשמח להציע שיחת בדיקה חינם "
        "קצרה שבה נבחן יחד אם יש תהליך אחד שכדאי לפשט{business}."
    ),
    "replied": (
        "שלום, ותודה על התגובה. אם מתאים לכם, אפשר לקבוע שיחת בדיקה "
        "חינם קצרה כדי לעבור יחד על הצורך{business} ולהבין אם יש כיוון "
        "שמתאים לכם."
    ),
    "meeting": (
        "שלום, ותודה על קביעת הפגישה. לקראתה, אפשר לקיים שיחת בדיקה "
        "חינם קצרה כדי למקד את הנושאים שחשובים לכם{business}."
    ),
}


def _normalise(value: object) -> str:
    """Return ``value`` as a stripped string, unwrapping enums."""
    raw = getattr(value, "value", value)
    if raw is None:
        return ""
    return str(raw).strip()


def followup_message(lead: Lead) -> str:
    """Build the Hebrew follow-up message for ``lead``.

    The wording follows ``lead.status`` (``new`` / ``contacted`` /
    ``replied`` / ``meeting``) and mentions ``lead.business_type`` when
    one is set. Every message offers a short, free check call, ends with
    the opt-out line and is signed "System Business".

    Raises:
        ValueError: if the lead is closed (``won``, ``lost`` or
            ``do_not_contact``) or its status is not recognised.
    """
    status = _normalise(getattr(lead, "status", None)).lower()

    if status in _BLOCKED_STATUSES:
        raise ValueError(
            f"no follow-up message for a lead with status {status!r}"
        )

    opening_template = _OPENINGS.get(status)
    if opening_template is None:
        raise ValueError(f"unknown lead status: {status!r}")

    business_type = _normalise(getattr(lead, "business_type", None))
    business = f" עבור {business_type}" if business_type else ""

    opening = opening_template.format(business=business)
    return f"{opening}\n{_EXIT_LINE}\n— {_SIGNATURE}"
