"""Domain model and matching logic for RealtyDesk.

All data is local. Demo records shipped with the product are fictional.
Matching is deterministic, explainable, and has no network dependency.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable, Optional

from .errors import ValidationError

CLIENT_KINDS = ("buyer", "renter")
LISTING_TYPES = ("sale", "rent")
CLIENT_STATUSES = ("new", "in_talks", "viewed", "negotiating", "closed")
PROPERTY_STATUSES = ("active", "sold", "rented", "archived")
FEATURES = (
    "parking", "elevator", "balcony", "renovated", "quiet", "near_school",
    "storage", "aircon", "accessible", "mamad", "garden", "furnished",
)
FEATURE_LABELS_HE = {
    "parking": "חניה", "elevator": "מעלית", "balcony": "מרפסת",
    "renovated": "משופצת", "quiet": "שקטה", "near_school": "קרובה לבית ספר",
    "storage": "מחסן", "aircon": "מיזוג", "accessible": "נגישה",
    "mamad": "ממ\"ד", "garden": "גינה", "furnished": "מרוהטת",
}
STATUS_LABELS_HE = {
    "new": "חדש", "in_talks": "בשיחות", "viewed": "צפה בנכס",
    "negotiating": "במשא ומתן", "closed": "נסגר",
}
KIND_LABELS_HE = {"buyer": "קונה", "renter": "שוכר"}
LISTING_LABELS_HE = {"sale": "למכירה", "rent": "להשכרה"}
PROPERTY_STATUS_LABELS_HE = {
    "active": "פעיל", "sold": "נמכר", "rented": "הושכר", "archived": "בארכיון",
}
# A property priced up to this fraction above budget can still match,
# with a reduced budget score and an explicit reason.
OVER_BUDGET_TOLERANCE = 0.05
MATCH_THRESHOLD = 50

_PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s]{6,18}$")


def _clean_text(value, field_name, *, required=True, max_len=200):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be text")
    value = " ".join(value.strip().split())
    if required and not value:
        raise ValidationError(f"{field_name} is required")
    if len(value) > max_len:
        raise ValidationError(f"{field_name} is too long (max {max_len})")
    return value


def validate_phone(value, field_name="phone"):
    value = _clean_text(value, field_name, max_len=30)
    if not _PHONE_RE.match(value):
        raise ValidationError(f"{field_name} is not a valid phone number")
    return value


def validate_date(value, field_name="date"):
    """Accept a date or ISO string; return a date (or None for empty)."""
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            raise ValidationError(f"{field_name} must be YYYY-MM-DD") from None
    raise ValidationError(f"{field_name} must be YYYY-MM-DD")


def _validate_choice(value, choices, field_name):
    if value not in choices:
        raise ValidationError(
            f"{field_name} must be one of: {', '.join(choices)}")
    return value


def normalize_areas(areas):
    if areas is None:
        return []
    if isinstance(areas, str):
        areas = re.split(r"[,;|]", areas)
    out, seen = [], set()
    for area in areas:
        if not str(area).strip():
            continue
        area = _clean_text(str(area), "area", max_len=80)
        key = area.casefold()
        if key not in seen:
            seen.add(key)
            out.append(area)
    return out


def normalize_features(features, field_name="features"):
    if features is None:
        return []
    if isinstance(features, str):
        features = re.split(r"[,;|\s]+", features.strip())
    out = []
    for feat in features:
        if not feat:
            continue
        feat = str(feat).strip().lower()
        if feat not in FEATURES:
            raise ValidationError(
                f"unknown {field_name} value {feat!r}; "
                f"allowed: {', '.join(FEATURES)}")
        if feat not in out:
            out.append(feat)
    return out


def _validate_money(value, field_name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(str(value).replace(",", "").replace("₪", "").strip())
        except (TypeError, ValueError):
            raise ValidationError(f"{field_name} must be a number") from None
    if value <= 0:
        raise ValidationError(f"{field_name} must be positive")
    if value > 1_000_000_000:
        raise ValidationError(f"{field_name} is unreasonably large")
    return int(round(value))


def _validate_rooms(value, field_name):
    if isinstance(value, bool):
        raise ValidationError(f"{field_name} must be a number")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{field_name} must be a number") from None
    if value <= 0 or value > 30:
        raise ValidationError(f"{field_name} must be between 0.5 and 30")
    # Rooms come in half steps (3.5 is common in Israel).
    if abs(value * 2 - round(value * 2)) > 1e-9:
        raise ValidationError(f"{field_name} must be in half-room steps")
    return value


@dataclass
class Client:
    name: str
    phone: str
    kind: str = "buyer"                 # buyer | renter
    budget_max: int = 0                 # ILS; sale price or monthly rent
    budget_min: int = 0
    areas: list = field(default_factory=list)
    rooms_min: float = 0
    rooms_max: float = 0                # 0 = no upper bound
    requirements: list = field(default_factory=list)
    status: str = "new"
    follow_up_date: Optional[date] = None
    notes: str = ""
    id: Optional[int] = None
    created_at: str = ""

    def __post_init__(self):
        self.name = _clean_text(self.name, "name")
        self.phone = validate_phone(self.phone)
        self.kind = _validate_choice(self.kind, CLIENT_KINDS, "kind")
        self.status = _validate_choice(self.status, CLIENT_STATUSES, "status")
        self.budget_max = _validate_money(self.budget_max, "budget_max")
        if isinstance(self.budget_min, str):
            _b = self.budget_min.strip()
            try:
                self.budget_min = float(_b) if _b else 0
            except ValueError:
                raise ValidationError("budget_min must be a number") from None
        if self.budget_min:
            self.budget_min = _validate_money(self.budget_min, "budget_min")
            if self.budget_min > self.budget_max:
                raise ValidationError("budget_min cannot exceed budget_max")
        self.areas = normalize_areas(self.areas)
        for _f in ("rooms_min", "rooms_max"):
            _v = getattr(self, _f)
            if isinstance(_v, str):
                try:
                    setattr(self, _f, float(_v) if _v.strip() else 0)
                except ValueError:
                    raise ValidationError(f"{_f} must be a number") from None
        if self.rooms_min:
            self.rooms_min = _validate_rooms(self.rooms_min, "rooms_min")
        if self.rooms_max:
            self.rooms_max = _validate_rooms(self.rooms_max, "rooms_max")
            if self.rooms_min and self.rooms_max < self.rooms_min:
                raise ValidationError("rooms_max cannot be below rooms_min")
        self.requirements = normalize_features(self.requirements, "requirements")
        self.follow_up_date = validate_date(self.follow_up_date, "follow_up_date")
        self.notes = _clean_text(self.notes, "notes", required=False, max_len=2000)

    @property
    def is_open(self):
        return self.status != "closed"

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "phone": self.phone,
            "kind": self.kind, "budget_min": self.budget_min,
            "budget_max": self.budget_max, "areas": list(self.areas),
            "rooms_min": self.rooms_min, "rooms_max": self.rooms_max,
            "requirements": list(self.requirements), "status": self.status,
            "follow_up_date": self.follow_up_date.isoformat()
                if self.follow_up_date else "",
            "notes": self.notes, "created_at": self.created_at,
        }


@dataclass
class Property:
    address: str
    price: int = 0                      # ILS; sale price or monthly rent
    area: str = ""
    city: str = ""
    listing_type: str = "sale"          # sale | rent
    rooms: float = 0
    floor: int = 0
    total_floors: int = 0
    owner_name: str = ""
    owner_phone: str = ""
    features: list = field(default_factory=list)
    status: str = "active"
    notes: str = ""
    id: Optional[int] = None
    created_at: str = ""

    def __post_init__(self):
        self.address = _clean_text(self.address, "address")
        self.area = _clean_text(self.area, "area", required=False, max_len=80)
        self.city = _clean_text(self.city, "city", required=False, max_len=80)
        self.listing_type = _validate_choice(
            self.listing_type, LISTING_TYPES, "listing_type")
        self.status = _validate_choice(
            self.status, PROPERTY_STATUSES, "status")
        self.price = _validate_money(self.price, "price")
        self.rooms = _validate_rooms(self.rooms, "rooms")
        for name in ("floor", "total_floors"):
            value = getattr(self, name)
            if isinstance(value, bool):
                raise ValidationError(f"{name} must be an integer")
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValidationError(f"{name} must be an integer") from None
            if value < -3 or value > 200:
                raise ValidationError(f"{name} is out of range")
            setattr(self, name, value)
        if self.total_floors and self.floor > self.total_floors:
            raise ValidationError("floor cannot exceed total_floors")
        self.owner_name = _clean_text(
            self.owner_name, "owner_name", required=False)
        if self.owner_phone:
            self.owner_phone = validate_phone(self.owner_phone, "owner_phone")
        self.features = normalize_features(self.features)
        self.notes = _clean_text(self.notes, "notes", required=False, max_len=2000)

    @property
    def is_active(self):
        return self.status == "active"

    @property
    def location(self):
        parts = [p for p in (self.address, self.area, self.city) if p]
        return ", ".join(parts)

    def to_dict(self):
        return {
            "id": self.id, "address": self.address, "area": self.area,
            "city": self.city, "listing_type": self.listing_type,
            "price": self.price, "rooms": self.rooms, "floor": self.floor,
            "total_floors": self.total_floors, "owner_name": self.owner_name,
            "owner_phone": self.owner_phone, "features": list(self.features),
            "status": self.status, "notes": self.notes,
            "created_at": self.created_at,
        }


@dataclass
class Match:
    client: Client
    property: Property
    score: int
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def to_dict(self):
        return {
            "client_id": self.client.id, "client_name": self.client.name,
            "property_id": self.property.id,
            "property_address": self.property.location,
            "score": self.score, "reasons": list(self.reasons),
            "warnings": list(self.warnings),
        }


def format_ils(amount):
    return f"{int(amount):,} ₪"


def format_rooms(rooms):
    return str(int(rooms)) if float(rooms).is_integer() else str(rooms)


def _area_matches(client, prop):
    if not client.areas:
        return None  # no preference
    wanted = {a.casefold() for a in client.areas}
    for candidate in (prop.area, prop.city):
        if candidate and candidate.casefold() in wanted:
            return candidate
    return ""


def score_match(client, prop):
    """Return a Match, or None when a hard rule rules the pair out.

    Hard rules: kind/listing compatibility, closed client, inactive
    property, price more than 5% over budget, rooms outside the wanted
    range, and any missing required feature.  Everything else is scored
    out of 100 (budget 30, area 25, rooms 20, features 25) with Hebrew
    reasons an agent can read to the client.
    """
    if not client.is_open or not prop.is_active:
        return None
    if (client.kind == "buyer") != (prop.listing_type == "sale"):
        return None
    if prop.price > client.budget_max * (1 + OVER_BUDGET_TOLERANCE):
        return None
    if client.rooms_min and prop.rooms < client.rooms_min:
        return None
    if client.rooms_max and prop.rooms > client.rooms_max:
        return None
    missing = [r for r in client.requirements if r not in prop.features]
    if missing:
        return None

    reasons, warnings = [], []
    # Budget (30)
    if prop.price <= client.budget_max:
        headroom = 1 - prop.price / client.budget_max
        budget_score = 22 + round(8 * min(headroom / 0.25, 1.0))
        reasons.append(
            f"מחיר {format_ils(prop.price)} בתוך התקציב "
            f"(עד {format_ils(client.budget_max)})")
        if client.budget_min and prop.price < client.budget_min:
            warnings.append("המחיר מתחת למינימום שהלקוח ציין — כדאי לבדוק למה")
            budget_score = max(budget_score - 5, 0)
    else:
        over = prop.price / client.budget_max - 1
        budget_score = max(4, round(14 * (1 - over / OVER_BUDGET_TOLERANCE)))
        warnings.append(
            f"המחיר {format_ils(prop.price)} גבוה ב-{over:.0%} מהתקציב "
            f"({format_ils(client.budget_max)}) — אולי ניתן למשא ומתן")
    # Area (25)
    area_hit = _area_matches(client, prop)
    if area_hit is None:
        area_score = 15
        reasons.append("הלקוח לא הגביל אזור")
    elif area_hit:
        area_score = 25
        reasons.append(f"באזור המבוקש: {area_hit}")
    else:
        area_score = 0
        warnings.append(
            f"הנכס ב{prop.area or prop.city or 'אזור אחר'}, "
            f"לא באזורים המבוקשים ({', '.join(client.areas)})")
    # Rooms (20)
    if client.rooms_min:
        if prop.rooms == client.rooms_min:
            rooms_score = 20
        elif prop.rooms <= client.rooms_min + 1:
            rooms_score = 17
        else:
            rooms_score = 13
        reasons.append(
            f"{format_rooms(prop.rooms)} חדרים "
            f"(הלקוח מחפש מ-{format_rooms(client.rooms_min)})")
    else:
        rooms_score = 14
        reasons.append(f"{format_rooms(prop.rooms)} חדרים")
    # Features (25): all requirements are present (hard rule above).
    if client.requirements:
        feature_score = 25
        labels = ", ".join(FEATURE_LABELS_HE[r] for r in client.requirements)
        reasons.append(f"כל הדרישות מתקיימות: {labels}")
    else:
        feature_score = 16
        if prop.features:
            labels = ", ".join(FEATURE_LABELS_HE[f] for f in prop.features)
            reasons.append(f"כולל: {labels}")

    score = budget_score + area_score + rooms_score + feature_score
    score = max(0, min(100, score))
    if score < MATCH_THRESHOLD:
        return None
    return Match(client=client, property=prop, score=score,
                 reasons=reasons, warnings=warnings)


def matches_for_client(client, properties):
    found = [m for p in properties if (m := score_match(client, p))]
    return sorted(found, key=lambda m: (-m.score, m.property.price,
                                        m.property.id or 0))


def matches_for_property(prop, clients):
    found = [m for c in clients if (m := score_match(c, prop))]
    return sorted(found, key=lambda m: (-m.score, m.client.name,
                                        m.client.id or 0))


def all_matches(clients, properties):
    found = []
    for client in clients:
        found.extend(matches_for_client(client, properties))
    return sorted(found, key=lambda m: (-m.score, m.client.name,
                                        m.property.price))


def follow_up_state(client, today=None):
    """overdue | today | upcoming | none | closed"""
    today = today or date.today()
    if not client.is_open:
        return "closed"
    if client.follow_up_date is None:
        return "none"
    if client.follow_up_date < today:
        return "overdue"
    if client.follow_up_date == today:
        return "today"
    if client.follow_up_date <= today + timedelta(days=7):
        return "upcoming"
    return "later"


def due_clients(clients, today=None, include_upcoming=False):
    """Clients to call back: overdue first, then due today.

    Sorted by follow-up date, then pipeline stage (negotiating first).
    """
    today = today or date.today()
    stage_rank = {"negotiating": 0, "viewed": 1, "in_talks": 2, "new": 3}
    wanted = {"overdue", "today"} | ({"upcoming"} if include_upcoming else set())
    due = [c for c in clients if follow_up_state(c, today) in wanted]
    return sorted(due, key=lambda c: (c.follow_up_date,
                                      stage_rank.get(c.status, 9), c.name))


def whatsapp_message(match, agent_name=""):
    """Ready-to-send Hebrew WhatsApp text for one match.

    Generated text only: RealtyDesk never sends messages by itself.
    The agent reviews, copies, and sends from their own WhatsApp.
    """
    client, prop = match.client, match.property
    first_name = client.name.split()[0] if client.name.split() else client.name
    price_line = (f"מחיר: {format_ils(prop.price)}"
                  if prop.listing_type == "sale"
                  else f"שכירות חודשית: {format_ils(prop.price)}")
    lines = [
        f"שלום {first_name},",
        "מצאתי נכס שיכול להתאים למה שחיפשת:",
        f"📍 {prop.location}",
        f"🛏️ {format_rooms(prop.rooms)} חדרים, קומה {prop.floor}",
        f"💰 {price_line}",
    ]
    if prop.features:
        labels = ", ".join(FEATURE_LABELS_HE[f] for f in prop.features)
        lines.append(f"✨ כולל: {labels}")
    lines.append("רוצה שאקבע לנו סיור בנכס השבוע?")
    if agent_name:
        lines.append(f"— {agent_name}")
    return "\n".join(lines)


def pipeline_counts(clients):
    counts = {status: 0 for status in CLIENT_STATUSES}
    for client in clients:
        counts[client.status] += 1
    return counts
