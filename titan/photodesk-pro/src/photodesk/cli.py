"""Command line interface for PhotoDesk Pro."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

from . import domain as d
from . import io_csv
from .errors import PhotoError
from .reports import Reports
from .services import PhotoService


def _print(value, as_json=False):
    if as_json or isinstance(value, (dict, list)):
        print(json.dumps(value, indent=2, default=str))
    else:
        print(value)


def _money(text, currency=None):
    return d.parse_money(text, currency=currency)


def _demo_path():
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "examples",
                                       "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "..", "..", "examples",
                                   "demo-data.json"))
    candidates.append(os.path.join(os.getcwd(), "examples",
                                   "demo-data.json"))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def seed_demo(service, path=None, force=False):
    """Idempotent demo seed; refuses to merge into live data."""
    if service.settings().get("demo_seeded") == "1":
        return {"seeded": False, "reason": "demo already seeded"}
    existing = {table: len(service.store.all(table))
                for table in ("clients", "photographers", "bookings",
                              "packages")}
    if any(existing.values()) and not force:
        raise PhotoError(
            "demo data would merge into a database that already "
            f"has records {existing}; use a fresh --db file or "
            "pass --force", "DEMO")
    with open(path or _demo_path(), encoding="utf-8") as handle:
        data = json.load(handle)
    today = service.today()
    counts = {}

    def rel(days):
        return (today + timedelta(days=days)).isoformat() \
            if days is not None else ""

    # Next date with the given weekday (0=Mon) at least `days` ahead,
    # so demo shoots always land on a photographer's working day.
    def rel_weekday(days, weekday):
        candidate = today + timedelta(days=days)
        while candidate.weekday() != weekday:
            candidate += timedelta(days=1)
        return candidate.isoformat()

    with service.store.transaction():
        if data.get("settings"):
            service.update_settings(**data["settings"])
        people = {}
        for member in data.get("photographers", []):
            member = dict(member)
            for field in ("insurance_expires_on", "license_expires_on"):
                days = member.pop(field + "_in_days", None)
                if days is not None:
                    member[field] = rel(days)
            row = service.add_photographer(**member)
            people[row["name"]] = row["id"]
        spaces = {row["name"]: row["id"] for row in
                  (service.add_space(**spec)
                   for spec in data.get("spaces", []))}
        gear = {}
        for spec in data.get("gear", []):
            spec = dict(spec)
            days = spec.pop("maintenance_until_in_days", None)
            if days is not None:
                spec["maintenance_until"] = rel(days)
            row = service.add_gear(**spec)
            gear[row["name"]] = row["id"]
        packages = {}
        for spec in data.get("packages", []):
            spec = dict(spec)
            addons = spec.pop("addons", [])
            row = service.add_package(**spec)
            packages[row["name"]] = row["id"]
            for addon in addons:
                service.add_package_addon(row["id"], **addon)
        clients = {row["name"]: row["id"] for row in
                   (service.add_client(**spec)
                    for spec in data.get("clients", []))}
        counts.update({"photographers": len(people), "spaces": len(spaces),
                       "gear": len(gear), "packages": len(packages),
                       "clients": len(clients)})
        booking_count = order_count = 0
        for spec in data.get("bookings", []):
            spec = dict(spec)
            client_id = clients[spec.pop("client")]
            photographer_id = people.get(spec.pop("photographer", None))
            package_id = packages.get(spec.pop("package", None))
            space_id = spaces.get(spec.pop("space", None))
            days = spec.pop("shoot_in_days", None)
            weekday = spec.pop("shoot_weekday", None)
            if days is not None:
                spec["shoot_date"] = (rel_weekday(days, weekday)
                                      if weekday is not None
                                      else rel(days))
            final_status = spec.pop("final_status", None)
            sign = spec.pop("sign_contract", False)
            pay_deposit = spec.pop("pay_deposit", False)
            pay_all = spec.pop("pay_all", False)
            proof = spec.pop("proof", None)
            addons = spec.pop("addons", [])
            gear_names = spec.pop("gear", [])
            staff = spec.pop("staff", [])
            orders = spec.pop("orders", [])
            booking = service.add_booking(
                client_id, photographer_id=photographer_id,
                package_id=package_id, space_id=space_id, **spec)
            booking_count += 1
            bid = booking["id"]
            for addon in addons:
                service.add_booking_addon(bid, **addon)
            for name in gear_names:
                service.reserve_gear(bid, gear[name])
            for assignment in staff:
                assignment = dict(assignment)
                service.assign_staff(
                    bid, people[assignment.pop("photographer")],
                    **assignment)
            if sign:
                service.sign_booking_flags(bid, contract=True,
                                           model_release=True)
            if pay_deposit or pay_all:
                for payment in service.list_payments(booking_id=bid):
                    if payment["status"] == "due" and (
                            pay_all or payment["kind"] == "deposit"):
                        service.record_payment(payment["id"])
            if final_status and final_status != booking["status"]:
                path = ["booked", "shot", "culling", "editing",
                        "proofing", "delivered", "archived"]
                start = path.index(booking["status"]) \
                    if booking["status"] in path else -1
                for step in path[start + 1:path.index(final_status) + 1]:
                    service.set_booking_status(bid, step)
            if proof:
                service.record_proof_selection(bid, **proof)
            for order in orders:
                service.add_order(client_id, booking_id=bid, **order)
                order_count += 1
        for spec in data.get("gift_cards", []):
            spec = dict(spec)
            days = spec.pop("expires_in_days", None)
            if days is not None:
                spec["expires_date"] = rel(days)
            service.add_gift_card(**spec)
        for spec in data.get("packs", []):
            spec = dict(spec)
            spec["client_id"] = clients[spec.pop("client")]
            days = spec.pop("expires_in_days", None)
            if days is not None:
                spec["expires_date"] = rel(days)
            service.add_pack(**spec)
        for spec in data.get("waitlist", []):
            spec = dict(spec)
            spec["client_id"] = clients[spec.pop("client")]
            if spec.get("package"):
                spec["package_id"] = packages[spec.pop("package")]
            if spec.get("photographer"):
                spec["photographer_id"] = people[
                    spec.pop("photographer")]
            days = spec.pop("preferred_in_days", None)
            if days is not None:
                spec["preferred_date"] = rel(days)
            service.add_waitlist(**spec)
        for spec in data.get("expenses", []):
            spec = dict(spec)
            days = spec.pop("expense_days_ago", None)
            if days is not None:
                spec["expense_date"] = rel(-days)
            service.add_expense(**spec)
        counts["bookings"] = booking_count
        counts["orders"] = order_count
        service.store.set_setting("demo_seeded", "1")
    return {"seeded": True, "counts": counts}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="photodesk",
        description="PhotoDesk Pro - local-first photography studio "
                    "management. Money arguments are decimal amounts "
                    "like 1250.00.")
    parser.add_argument("--db", default=os.environ.get(
        "PHOTODESK_DB", "photodesk.db"),
        help="SQLite database file (default photodesk.db)")
    parser.add_argument("--json", action="store_true",
                        help="print JSON output")
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name, help_text):
        parser = sub.add_parser(name, help=help_text)
        parser.add_argument("--json", action="store_true",
                            default=argparse.SUPPRESS,
                            help="print JSON output (the default)")
        return parser

    def edit_cmd(name, help_text, id_name, fields):
        """fields: [(flag, dest, type, choices)] all optional."""
        p = cmd(name, help_text)
        p.add_argument(id_name, type=int)
        for flag, dest, kind, choices in fields:
            kwargs = {"dest": dest, "default": None}
            if kind is bool:
                kwargs["action"] = argparse.BooleanOptionalAction
            elif kind is not None:
                kwargs["type"] = kind
            if choices:
                kwargs["choices"] = choices
            p.add_argument(flag, **kwargs)
        return p

    p = cmd("demo", "seed realistic demo data (idempotent; refuses "
            "a non-empty database without --force)")
    p.add_argument("--file", default=None)
    p.add_argument("--force", action="store_true")
    p = cmd("serve", "start the local web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8769)
    p.add_argument("--open", action="store_true", dest="open_browser")
    cmd("settings", "show settings")
    p = cmd("set", "update a setting, e.g. set currency=EUR")
    p.add_argument("pairs", nargs="+")

    # clients / leads
    p = cmd("client-add", "add a client / lead")
    p.add_argument("name")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--type", default="family", dest="client_type",
                   choices=d.CLIENT_TYPES)
    p.add_argument("--source", default="other", choices=d.CLIENT_SOURCES)
    p.add_argument("--lead-status", default="lead",
                   choices=d.LEAD_STATUSES)
    p.add_argument("--followup", default="", dest="next_followup_date")
    p.add_argument("--model-release", default="pending",
                   choices=d.MODEL_RELEASE_STATUSES)
    p.add_argument("--allergies", default="")
    p.add_argument("--has-pet", action="store_true")
    p.add_argument("--is-minor", action="store_true")
    p.add_argument("--guardian", default="", dest="guardian_name")
    p.add_argument("--guardian-consent", action="store_true")
    p.add_argument("--notes", default="")
    p = cmd("client-list", "list clients")
    p.add_argument("--type", default=None, dest="client_type",
                   choices=d.CLIENT_TYPES)
    p.add_argument("--lead-status", default=None, choices=d.LEAD_STATUSES)
    p.add_argument("--include-inactive", action="store_true")
    p = cmd("client-show", "show one client")
    p.add_argument("client_id", type=int)
    edit_cmd("client-edit", "edit a client", "client_id", [
        ("--name", "name", None, None), ("--email", "email", None, None),
        ("--phone", "phone", None, None),
        ("--type", "client_type", None, d.CLIENT_TYPES),
        ("--source", "source", None, d.CLIENT_SOURCES),
        ("--model-release", "model_release", None,
         d.MODEL_RELEASE_STATUSES),
        ("--allergies", "allergies", None, None),
        ("--has-pet", "has_pet", bool, None),
        ("--is-minor", "is_minor", bool, None),
        ("--guardian", "guardian_name", None, None),
        ("--guardian-consent", "guardian_consent", bool, None),
        ("--followup", "next_followup_date", None, None),
        ("--notes", "notes", None, None),
        ("--active", "active", bool, None)])
    p = cmd("client-deactivate", "deactivate a client")
    p.add_argument("client_id", type=int)
    p = cmd("client-delete", "delete a client")
    p.add_argument("client_id", type=int)
    p = cmd("lead-status", "move a lead through the pipeline")
    p.add_argument("client_id", type=int)
    p.add_argument("status", choices=d.LEAD_STATUSES)
    p.add_argument("--followup", default=None,
                   dest="next_followup_date")
    cmd("leads-followup", "leads whose follow-up date has arrived")
    p = cmd("client-value", "client lifetime value by currency")
    p.add_argument("client_id", type=int)

    # photographers
    p = cmd("photographer-add", "add a photographer")
    p.add_argument("name")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--specialties", default="")
    p.add_argument("--work-start", default="09:00")
    p.add_argument("--work-end", default="18:00")
    p.add_argument("--work-days", default="0,1,2,3,4",
                   help="weekday numbers, Monday=0")
    p.add_argument("--commission-bps", type=int, default=0)
    p.add_argument("--license-expires", default="",
                   dest="license_expires_on")
    p.add_argument("--insurance-expires", default="",
                   dest="insurance_expires_on")
    p.add_argument("--notes", default="")
    p = cmd("photographer-list", "list photographers")
    p.add_argument("--include-inactive", action="store_true")
    edit_cmd("photographer-edit", "edit a photographer",
             "photographer_id", [
                 ("--name", "name", None, None),
                 ("--email", "email", None, None),
                 ("--phone", "phone", None, None),
                 ("--specialties", "specialties", None, None),
                 ("--work-start", "work_start", None, None),
                 ("--work-end", "work_end", None, None),
                 ("--work-days", "work_days", None, None),
                 ("--commission-bps", "commission_bps", int, None),
                 ("--license-expires", "license_expires_on", None, None),
                 ("--insurance-expires", "insurance_expires_on", None,
                  None),
                 ("--notes", "notes", None, None),
                 ("--active", "active", bool, None)])
    p = cmd("photographer-deactivate", "deactivate a photographer")
    p.add_argument("photographer_id", type=int)
    p = cmd("photographer-delete", "delete a photographer")
    p.add_argument("photographer_id", type=int)
    cmd("photographer-warnings", "license/insurance expiry warnings")
    p = cmd("timeoff-add", "add photographer time off")
    p.add_argument("photographer_id", type=int)
    p.add_argument("start_date")
    p.add_argument("end_date")
    p.add_argument("--reason", default="")
    p = cmd("timeoff-list", "list time off")
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p = cmd("timeoff-delete", "delete time off")
    p.add_argument("time_off_id", type=int)

    # packages / spaces / gear
    p = cmd("package-add", "add a session package")
    p.add_argument("name")
    p.add_argument("--session-type", default="portrait",
                   choices=d.SESSION_TYPES)
    p.add_argument("--duration", type=int, default=60,
                   dest="duration_min")
    p.add_argument("--price", default="0")
    p.add_argument("--currency", default=None)
    p.add_argument("--digitals", type=int, default=0,
                   dest="included_digitals")
    p.add_argument("--prints", type=int, default=0,
                   dest="included_prints")
    p.add_argument("--deposit-percent", type=int, default=None)
    p.add_argument("--turnaround-days", type=int, default=14)
    p.add_argument("--buffer", type=int, default=None, dest="buffer_min")
    p.add_argument("--description", default="")
    p = cmd("package-list", "list packages")
    p.add_argument("--include-inactive", action="store_true")
    edit_cmd("package-edit", "edit a package", "package_id", [
        ("--name", "name", None, None),
        ("--session-type", "session_type", None, d.SESSION_TYPES),
        ("--duration", "duration_min", int, None),
        ("--price", "price", None, None),
        ("--currency", "currency", None, None),
        ("--digitals", "included_digitals", int, None),
        ("--prints", "included_prints", int, None),
        ("--deposit-percent", "deposit_percent", int, None),
        ("--turnaround-days", "turnaround_days", int, None),
        ("--buffer", "buffer_min", int, None),
        ("--description", "description", None, None),
        ("--active", "active", bool, None)])
    p = cmd("package-deactivate", "deactivate a package")
    p.add_argument("package_id", type=int)
    p = cmd("package-delete", "delete a package")
    p.add_argument("package_id", type=int)
    p = cmd("addon-add", "add a package add-on")
    p.add_argument("package_id", type=int)
    p.add_argument("name")
    p.add_argument("--price", default="0")
    p = cmd("addon-list", "list package add-ons")
    p.add_argument("--package", type=int, default=None, dest="package_id")
    edit_cmd("addon-edit", "edit a package add-on", "addon_id", [
        ("--name", "name", None, None), ("--price", "price", None, None),
        ("--active", "active", bool, None)])
    p = cmd("addon-delete", "delete a package add-on")
    p.add_argument("addon_id", type=int)

    p = cmd("space-add", "add a studio space")
    p.add_argument("name")
    p.add_argument("--type", default="studio-room", dest="space_type",
                   choices=d.SPACE_TYPES)
    p.add_argument("--capacity", type=int, default=10)
    p.add_argument("--notes", default="")
    p = cmd("space-list", "list spaces")
    p.add_argument("--include-inactive", action="store_true")
    edit_cmd("space-edit", "edit a space", "space_id", [
        ("--name", "name", None, None),
        ("--type", "space_type", None, d.SPACE_TYPES),
        ("--capacity", "capacity", int, None),
        ("--notes", "notes", None, None),
        ("--active", "active", bool, None)])
    p = cmd("space-deactivate", "deactivate a space")
    p.add_argument("space_id", type=int)
    p = cmd("space-delete", "delete a space")
    p.add_argument("space_id", type=int)

    p = cmd("gear-add", "add equipment")
    p.add_argument("name")
    p.add_argument("--category", default="other",
                   choices=d.GEAR_CATEGORIES)
    p.add_argument("--serial", default="")
    p.add_argument("--status", default="available",
                   choices=d.GEAR_STATUSES)
    p.add_argument("--maintenance-until", default="")
    p.add_argument("--replacement", default="0")
    p.add_argument("--assigned-to", type=int, default=None,
                   dest="assigned_photographer_id")
    p.add_argument("--notes", default="")
    p = cmd("gear-list", "list equipment")
    p.add_argument("--status", default=None, choices=d.GEAR_STATUSES)
    p.add_argument("--include-inactive", action="store_true")
    edit_cmd("gear-edit", "edit equipment", "gear_id", [
        ("--name", "name", None, None),
        ("--category", "category", None, d.GEAR_CATEGORIES),
        ("--serial", "serial", None, None),
        ("--status", "status", None, d.GEAR_STATUSES),
        ("--maintenance-until", "maintenance_until", None, None),
        ("--replacement", "replacement", None, None),
        ("--assigned-to", "assigned_photographer_id", int, None),
        ("--notes", "notes", None, None),
        ("--active", "active", bool, None)])
    p = cmd("gear-deactivate", "deactivate equipment")
    p.add_argument("gear_id", type=int)
    p = cmd("gear-delete", "delete equipment")
    p.add_argument("gear_id", type=int)
    p = cmd("gear-reserve", "reserve gear for a booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("gear_id", type=int)
    p = cmd("gear-reservations", "list gear reservations")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--gear", type=int, default=None, dest="gear_id")
    p = cmd("gear-checkout", "check reserved gear out")
    p.add_argument("link_id", type=int)
    p = cmd("gear-return", "return gear (returned/damaged/lost)")
    p.add_argument("link_id", type=int)
    p.add_argument("--condition", default="returned",
                   choices=("returned", "damaged", "lost"))
    p.add_argument("--damage-fee", default=None)
    p = cmd("gear-cancel-reservation", "cancel a gear reservation")
    p.add_argument("link_id", type=int)
    _add_rest(cmd, edit_cmd)
    return parser


def _add_rest(cmd, edit_cmd):
    # bookings
    p = cmd("booking-add", "add an inquiry or booked shoot")
    p.add_argument("client_id", type=int)
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p.add_argument("--package", type=int, default=None, dest="package_id")
    p.add_argument("--space", type=int, default=None, dest="space_id")
    p.add_argument("--date", default="", dest="shoot_date")
    p.add_argument("--start", default="10:00")
    p.add_argument("--duration", type=int, default=None,
                   dest="duration_min")
    p.add_argument("--buffer", type=int, default=None, dest="buffer_min")
    p.add_argument("--travel-min", type=int, default=None)
    p.add_argument("--travel-km", type=int, default=0)
    p.add_argument("--travel-fee", default=None,
                   help="override the per-km travel fee")
    p.add_argument("--location-type", default="studio",
                   choices=d.LOCATION_TYPES)
    p.add_argument("--location", default="")
    p.add_argument("--status", default="inquiry",
                   choices=("inquiry", "booked"))
    p.add_argument("--price", default=None)
    p.add_argument("--currency", default=None)
    p.add_argument("--deposit", default=None)
    p.add_argument("--turnaround-days", type=int, default=None)
    p.add_argument("--weather-hold", action="store_true")
    p.add_argument("--notes", default="")
    p = cmd("booking-list", "list bookings")
    p.add_argument("--status", default=None, choices=d.BOOKING_STATUSES)
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p.add_argument("--from", default="", dest="date_from")
    p.add_argument("--to", default="", dest="date_to")
    p = cmd("booking-show", "show a booking with balance")
    p.add_argument("booking_id", type=int)
    edit_cmd("booking-edit", "edit a booking", "booking_id", [
        ("--photographer", "photographer_id", int, None),
        ("--package", "package_id", int, None),
        ("--space", "space_id", int, None),
        ("--date", "shoot_date", None, None),
        ("--start", "start", None, None),
        ("--duration", "duration_min", int, None),
        ("--buffer", "buffer_min", int, None),
        ("--travel-min", "travel_min", int, None),
        ("--travel-km", "travel_km", int, None),
        ("--travel-fee", "travel_fee", None, None),
        ("--location-type", "location_type", None, d.LOCATION_TYPES),
        ("--location", "location", None, None),
        ("--price", "price", None, None),
        ("--deposit", "deposit", None, None),
        ("--turnaround-days", "turnaround_days", int, None),
        ("--weather-hold", "weather_hold", bool, None),
        ("--notes", "notes", None, None)])
    p = cmd("booking-delete", "delete a booking (no collected money)")
    p.add_argument("booking_id", type=int)
    p = cmd("booking-status", "move a booking through the pipeline")
    p.add_argument("booking_id", type=int)
    p.add_argument("status", choices=d.BOOKING_STATUSES)
    p.add_argument("--on", default=None, dest="on_date")
    p.add_argument("--reason", default="")
    p = cmd("booking-cancel", "cancel with deposit-forfeiture policy")
    p.add_argument("booking_id", type=int)
    p.add_argument("--on", default=None, dest="on_date")
    p.add_argument("--reason", default="")
    p = cmd("booking-reschedule", "reschedule a shoot")
    p.add_argument("booking_id", type=int)
    p.add_argument("new_date")
    p.add_argument("--start", default=None)
    p.add_argument("--reason", default="")
    p = cmd("booking-recurring", "book a recurring series")
    p.add_argument("client_id", type=int)
    p.add_argument("photographer_id", type=int)
    p.add_argument("package_id", type=int)
    p.add_argument("first_date")
    p.add_argument("--start", default="10:00")
    p.add_argument("--occurrences", type=int, default=4)
    p.add_argument("--interval-days", type=int, default=7)
    p.add_argument("--space", type=int, default=None, dest="space_id")
    p.add_argument("--location-type", default="studio",
                   choices=d.LOCATION_TYPES)
    p.add_argument("--location", default="")
    p = cmd("booking-weather-hold", "set/clear an outdoor weather hold")
    p.add_argument("booking_id", type=int)
    hold = p.add_mutually_exclusive_group()
    hold.add_argument("--hold", action="store_true", default=True)
    hold.add_argument("--clear", action="store_false", dest="hold")
    p.add_argument("--new-date", default=None)
    p = cmd("booking-proof", "record proofing gallery selection counts")
    p.add_argument("booking_id", type=int)
    p.add_argument("--total", type=int, default=None, dest="proof_total")
    p.add_argument("--selected", type=int, default=None,
                   dest="proof_selected")
    p = cmd("booking-addon-add", "add an add-on to a booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("name", nargs="?", default="")
    p.add_argument("--price", default="0")
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--addon", type=int, default=None, dest="addon_id")
    p = cmd("booking-addons", "list booking add-ons")
    p.add_argument("booking_id", type=int)
    p = cmd("booking-addon-delete", "delete a booking add-on")
    p.add_argument("addon_row_id", type=int)
    p = cmd("booking-balance", "booking total / paid / balance")
    p.add_argument("booking_id", type=int)
    p = cmd("booking-sign", "sign contract/release flags on a booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("--contract", action=argparse.BooleanOptionalAction,
                   default=None)
    p.add_argument("--model-release",
                   action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--minor-consent",
                   action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--print-release",
                   action=argparse.BooleanOptionalAction, default=None)

    # waitlist
    p = cmd("waitlist-add", "add a waitlist entry")
    p.add_argument("client_id", type=int)
    p.add_argument("--package", type=int, default=None, dest="package_id")
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p.add_argument("--space", type=int, default=None, dest="space_id")
    p.add_argument("--date", default="", dest="preferred_date")
    p.add_argument("--start", default="10:00")
    p.add_argument("--notes", default="")
    p = cmd("waitlist-list", "list waitlist entries")
    p.add_argument("--status", default=None, choices=d.WAITLIST_STATUSES)
    edit_cmd("waitlist-edit", "edit a waitlist entry", "waitlist_id", [
        ("--status", "status", None, d.WAITLIST_STATUSES),
        ("--date", "preferred_date", None, None),
        ("--notes", "notes", None, None)])
    p = cmd("waitlist-convert", "convert a waitlist entry to a booking")
    p.add_argument("waitlist_id", type=int)
    p.add_argument("--date", default=None, dest="shoot_date")
    p.add_argument("--start", default=None)
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p.add_argument("--space", type=int, default=None, dest="space_id")
    p = cmd("waitlist-delete", "delete a waitlist entry")
    p.add_argument("waitlist_id", type=int)

    # orders
    p = cmd("order-add", "add a print/product order")
    p.add_argument("client_id", type=int)
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--type", default="print", dest="product_type",
                   choices=d.PRODUCT_TYPES)
    p.add_argument("--description", default="")
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--unit-price", default="0")
    p.add_argument("--lab-cost", default="0")
    p.add_argument("--currency", default=None)
    p.add_argument("--vendor", default="")
    p.add_argument("--status", default="pending",
                   choices=("pending", "ordered"))
    p.add_argument("--notes", default="")
    p = cmd("order-list", "list orders")
    p.add_argument("--status", default=None, choices=d.ORDER_STATUSES)
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p = cmd("order-show", "show an order with margin")
    p.add_argument("order_id", type=int)
    p = cmd("order-status", "move an order through fulfilment")
    p.add_argument("order_id", type=int)
    p.add_argument("status", choices=d.ORDER_STATUSES)
    p.add_argument("--tracking", default=None)
    p.add_argument("--on", default=None, dest="on_date")
    edit_cmd("order-edit", "edit an order", "order_id", [
        ("--type", "product_type", None, d.PRODUCT_TYPES),
        ("--description", "description", None, None),
        ("--quantity", "quantity", int, None),
        ("--unit-price", "unit_price", None, None),
        ("--lab-cost", "lab_cost", None, None),
        ("--vendor", "vendor", None, None),
        ("--tracking", "tracking", None, None),
        ("--notes", "notes", None, None)])
    p = cmd("order-delete", "delete an order")
    p.add_argument("order_id", type=int)

    # payments / refunds / tips
    p = cmd("payment-schedule", "deposit + installments schedule")
    p.add_argument("booking_id", type=int)
    p.add_argument("--deposit-percent", type=int, default=None)
    p.add_argument("--installments", type=int, default=1)
    p.add_argument("--replace-unpaid", action="store_true")
    p = cmd("payment-add", "add a payment")
    p.add_argument("amount")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--order", type=int, default=None, dest="order_id")
    p.add_argument("--kind", default="installment",
                   choices=[k for k in d.PAYMENT_KINDS if k != "refund"])
    p.add_argument("--currency", default=None)
    p.add_argument("--method", default="card", choices=d.PAYMENT_METHODS)
    p.add_argument("--status", default="due", choices=d.PAYMENT_STATUSES)
    p.add_argument("--due", default="", dest="due_date")
    p.add_argument("--paid-date", default="")
    p.add_argument("--notes", default="")
    p = cmd("payment-record", "record a due payment as paid")
    p.add_argument("payment_id", type=int)
    p.add_argument("--paid-date", default=None)
    p.add_argument("--method", default=None, choices=d.PAYMENT_METHODS)
    p = cmd("payment-list", "list payments")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--status", default=None, choices=d.PAYMENT_STATUSES)
    edit_cmd("payment-edit", "edit an unpaid payment", "payment_id", [
        ("--amount", "amount", None, None),
        ("--due", "due_date", None, None),
        ("--method", "method", None, d.PAYMENT_METHODS),
        ("--kind", "kind", None,
         [k for k in d.PAYMENT_KINDS if k != "refund"]),
        ("--notes", "notes", None, None)])
    p = cmd("payment-void", "void an unpaid payment")
    p.add_argument("payment_id", type=int)
    p = cmd("payment-delete", "delete an unpaid payment")
    p.add_argument("payment_id", type=int)
    p = cmd("refund-add", "record a refund (capped at money held)")
    p.add_argument("amount")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--currency", default=None)
    p.add_argument("--method", default="bank-transfer",
                   choices=d.PAYMENT_METHODS)
    p.add_argument("--paid-date", default=None)
    p.add_argument("--reason", default="")
    p.add_argument("--override", action="store_true")
    p = cmd("tip-add", "record a tip on a booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("amount")
    p.add_argument("--method", default="card", choices=d.PAYMENT_METHODS)
    p.add_argument("--paid-date", default=None)

    # gift cards / packs
    p = cmd("giftcard-add", "issue a gift card")
    p.add_argument("amount")
    p.add_argument("--code", default=None)
    p.add_argument("--currency", default=None)
    p.add_argument("--expires", default="", dest="expires_date")
    p.add_argument("--purchaser", default="")
    p.add_argument("--recipient", default="")
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--method", default="card", choices=d.PAYMENT_METHODS)
    p.add_argument("--no-record-payment", action="store_true")
    p = cmd("giftcard-list", "list gift cards")
    p.add_argument("--status", default=None,
                   choices=d.GIFT_CARD_STATUSES)
    p = cmd("giftcard-show", "show a gift card by id or code")
    p.add_argument("gift_card_id", type=int, nargs="?", default=None)
    p.add_argument("--code", default=None)
    p = cmd("giftcard-redeem", "redeem a gift card")
    p.add_argument("code")
    p.add_argument("amount")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--idempotency-key", default=None)
    p = cmd("giftcard-void", "void a gift card")
    p.add_argument("gift_card_id", type=int)
    p = cmd("giftcard-ledger", "gift card ledger")
    p.add_argument("gift_card_id", type=int)

    p = cmd("pack-add", "sell a session pack")
    p.add_argument("client_id", type=int)
    p.add_argument("total_credits", type=int)
    p.add_argument("--name", default="Session pack")
    p.add_argument("--price", default="0")
    p.add_argument("--currency", default=None)
    p.add_argument("--expires", default="", dest="expires_date")
    p.add_argument("--method", default="card", choices=d.PAYMENT_METHODS)
    p.add_argument("--no-record-payment", action="store_true")
    p = cmd("pack-list", "list session packs")
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p.add_argument("--status", default=None, choices=d.PACK_STATUSES)
    p = cmd("pack-show", "show a session pack")
    p.add_argument("pack_id", type=int)
    p = cmd("pack-use", "use pack credits")
    p.add_argument("pack_id", type=int)
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--credits", type=int, default=1)
    p.add_argument("--idempotency-key", default=None)
    p = cmd("pack-refund-credit", "refund pack credits")
    p.add_argument("pack_id", type=int)
    p.add_argument("--credits", type=int, default=1)
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--idempotency-key", default=None)
    p = cmd("pack-void", "void a session pack")
    p.add_argument("pack_id", type=int)
    p = cmd("pack-ledger", "session pack ledger")
    p.add_argument("pack_id", type=int)

    # invoices / contracts
    p = cmd("invoice-create", "create a sequential VAT invoice")
    p.add_argument("client_id", type=int)
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--currency", default=None)
    p.add_argument("--issued", default=None, dest="issued_date")
    p.add_argument("--due", default=None, dest="due_date")
    p.add_argument("--vat-bps", type=int, default=None)
    p.add_argument("--line", action="append", required=True,
                   help="'description|quantity|unit price' "
                        "(repeatable)")
    p.add_argument("--notes", default="")
    p = cmd("invoice-list", "list invoices")
    p.add_argument("--status", default=None, choices=d.INVOICE_STATUSES)
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p = cmd("invoice-show", "show an invoice with lines")
    p.add_argument("invoice_id", type=int)
    p = cmd("invoice-status", "set invoice status")
    p.add_argument("invoice_id", type=int)
    p.add_argument("status", choices=d.INVOICE_STATUSES)
    p.add_argument("--no-record-payment", action="store_true")
    p.add_argument("--method", default="card", choices=d.PAYMENT_METHODS)

    p = cmd("contract-add", "add a contract / release record")
    p.add_argument("client_id", type=int)
    p.add_argument("--kind", default="contract", choices=d.CONTRACT_KINDS)
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--status", default="pending",
                   choices=d.CONTRACT_STATUSES)
    p.add_argument("--signed-date", default="")
    p.add_argument("--notes", default="")
    p = cmd("contract-list", "list contracts")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--client", type=int, default=None, dest="client_id")
    p = cmd("contract-status", "set contract status")
    p.add_argument("contract_id", type=int)
    p.add_argument("status", choices=d.CONTRACT_STATUSES)
    p.add_argument("--signed-date", default=None)
    p = cmd("contract-delete", "delete a contract record")
    p.add_argument("contract_id", type=int)

    # staff assignments / payroll / expenses
    p = cmd("staff-assign", "assign a second shooter / assistant")
    p.add_argument("booking_id", type=int)
    p.add_argument("photographer_id", type=int)
    p.add_argument("--role", default="second-shooter",
                   choices=d.STAFF_ROLES)
    p.add_argument("--flat-fee", default="0")
    p.add_argument("--hourly-rate", default="0")
    p.add_argument("--hours-minutes", type=int, default=None)
    p.add_argument("--notes", default="")
    p = cmd("assignments", "list staff assignments")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p.add_argument("--status", default=None,
                   choices=d.ASSIGNMENT_STATUSES)
    edit_cmd("assignment-edit", "edit a staff assignment",
             "assignment_id", [
                 ("--role", "role", None, d.STAFF_ROLES),
                 ("--status", "status", None, d.ASSIGNMENT_STATUSES),
                 ("--flat-fee", "flat_fee", None, None),
                 ("--hourly-rate", "hourly_rate", None, None),
                 ("--hours-minutes", "hours_minutes", int, None),
                 ("--notes", "notes", None, None)])
    p = cmd("assignment-delete", "delete a staff assignment")
    p.add_argument("assignment_id", type=int)
    p = cmd("payroll", "commission + assignment pay by photographer")
    p.add_argument("--from", default="", dest="date_from")
    p.add_argument("--to", default="", dest="date_to")

    p = cmd("expense-add", "record an expense")
    p.add_argument("category", choices=d.EXPENSE_CATEGORIES)
    p.add_argument("amount")
    p.add_argument("--date", default=None, dest="expense_date")
    p.add_argument("--description", default="")
    p.add_argument("--vendor", default="")
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--photographer", type=int, default=None,
                   dest="photographer_id")
    p.add_argument("--currency", default=None)
    p.add_argument("--vat-bps", type=int, default=0)
    p.add_argument("--receipt", default="", dest="receipt_ref")
    p.add_argument("--notes", default="")
    p = cmd("expense-list", "list expenses")
    p.add_argument("--category", default=None,
                   choices=d.EXPENSE_CATEGORIES)
    p.add_argument("--booking", type=int, default=None, dest="booking_id")
    p.add_argument("--from", default="", dest="date_from")
    p.add_argument("--to", default="", dest="date_to")
    edit_cmd("expense-edit", "edit an expense", "expense_id", [
        ("--category", "category", None, d.EXPENSE_CATEGORIES),
        ("--amount", "amount", None, None),
        ("--date", "expense_date", None, None),
        ("--description", "description", None, None),
        ("--vendor", "vendor", None, None),
        ("--vat-bps", "vat_bps", int, None),
        ("--receipt", "receipt_ref", None, None),
        ("--notes", "notes", None, None)])
    p = cmd("expense-delete", "delete an expense")
    p.add_argument("expense_id", type=int)

    # reports / io / backup
    p = cmd("report", "run a report")
    p.add_argument("name", choices=(
        "summary", "upcoming", "pipeline", "overdue", "balances",
        "revenue-month", "revenue-package", "revenue-photographer",
        "conversion", "sla", "utilization", "orders", "leads", "gear",
        "expenses", "profit"))
    p.add_argument("--days", type=int, default=90)
    p.add_argument("--from", default="", dest="date_from")
    p.add_argument("--to", default="", dest="date_to")
    for entity in ("clients", "photographers", "packages", "gear",
                   "bookings", "expenses"):
        p = cmd(f"export-{entity}", f"export {entity} as CSV")
        p.add_argument("--out", default=None)
        p = cmd(f"import-{entity}", f"import {entity} from CSV")
        p.add_argument("file")
        p.add_argument("--skip-duplicates", action="store_true")
    p = cmd("backup", "write a JSON backup")
    p.add_argument("--out", default=None)
    p = cmd("restore", "restore a JSON backup (validated first)")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true",
                   help="allow restoring an empty backup over live data")


def _collect(args, mapping):
    """mapping: dest -> service kwarg; keep only non-None values."""
    return {kwarg: getattr(args, dest) for dest, kwarg in mapping.items()
            if getattr(args, dest, None) is not None}


def _dispatch(service, args):
    cmd = args.command
    reports = Reports(service)
    currency = service.settings()["currency"]

    if cmd == "demo":
        return seed_demo(service, args.file, args.force)
    if cmd == "serve":
        from .web import serve
        return serve(service, args.host, args.port, args.open_browser)
    if cmd == "settings":
        return service.settings()
    if cmd == "set":
        pairs = {}
        for pair in args.pairs:
            if "=" not in pair:
                raise PhotoError(f"expected key=value: {pair}", "SETTING")
            key, value = pair.split("=", 1)
            pairs[key.strip()] = value.strip()
        return service.update_settings(**pairs)

    if cmd == "client-add":
        return service.add_client(
            args.name, email=args.email, phone=args.phone,
            client_type=args.client_type, source=args.source,
            notes=args.notes, allergies=args.allergies,
            has_pet=args.has_pet, is_minor=args.is_minor,
            guardian_name=args.guardian_name,
            guardian_consent=args.guardian_consent,
            model_release=args.model_release,
            lead_status=args.lead_status,
            next_followup_date=args.next_followup_date)
    if cmd == "client-list":
        return service.list_clients(args.include_inactive,
                                    args.client_type, args.lead_status)
    if cmd == "client-show":
        return service.get_client(args.client_id)
    if cmd == "client-edit":
        return service.update_client(args.client_id, **_collect(args, {
            "name": "name", "email": "email", "phone": "phone",
            "client_type": "client_type", "source": "source",
            "model_release": "model_release", "allergies": "allergies",
            "has_pet": "has_pet", "is_minor": "is_minor",
            "guardian_name": "guardian_name",
            "guardian_consent": "guardian_consent",
            "next_followup_date": "next_followup_date",
            "notes": "notes", "active": "active"}))
    if cmd == "client-deactivate":
        return service.deactivate_client(args.client_id)
    if cmd == "client-delete":
        return service.delete_client(args.client_id)
    if cmd == "lead-status":
        return service.set_lead_status(args.client_id, args.status,
                                       args.next_followup_date)
    if cmd == "leads-followup":
        return service.leads_due_followup()
    if cmd == "client-value":
        return service.client_lifetime_value(args.client_id)

    if cmd == "photographer-add":
        return service.add_photographer(
            args.name, email=args.email, phone=args.phone,
            specialties=args.specialties, work_start=args.work_start,
            work_end=args.work_end, work_days=args.work_days,
            commission_bps=args.commission_bps,
            license_expires_on=args.license_expires_on,
            insurance_expires_on=args.insurance_expires_on,
            notes=args.notes)
    if cmd == "photographer-list":
        return service.list_photographers(args.include_inactive)
    if cmd == "photographer-edit":
        return service.update_photographer(
            args.photographer_id, **_collect(args, {
                "name": "name", "email": "email", "phone": "phone",
                "specialties": "specialties",
                "work_start": "work_start", "work_end": "work_end",
                "work_days": "work_days",
                "commission_bps": "commission_bps",
                "license_expires_on": "license_expires_on",
                "insurance_expires_on": "insurance_expires_on",
                "notes": "notes", "active": "active"}))
    if cmd == "photographer-deactivate":
        return service.deactivate_photographer(args.photographer_id)
    if cmd == "photographer-delete":
        return service.delete_photographer(args.photographer_id)
    if cmd == "photographer-warnings":
        return service.photographer_warnings()
    if cmd == "timeoff-add":
        return service.add_time_off(args.photographer_id,
                                    args.start_date, args.end_date,
                                    args.reason)
    if cmd == "timeoff-list":
        return service.list_time_off(args.photographer_id)
    if cmd == "timeoff-delete":
        return service.delete_time_off(args.time_off_id)

    if cmd == "package-add":
        return service.add_package(
            args.name, session_type=args.session_type,
            duration_min=args.duration_min,
            price_cents=_money(args.price, args.currency or currency),
            currency=args.currency,
            included_digitals=args.included_digitals,
            included_prints=args.included_prints,
            deposit_percent=args.deposit_percent,
            turnaround_days=args.turnaround_days,
            buffer_min=args.buffer_min, description=args.description)
    if cmd == "package-list":
        return service.list_packages(args.include_inactive)
    if cmd == "package-edit":
        values = _collect(args, {
            "name": "name", "session_type": "session_type",
            "duration_min": "duration_min", "currency": "currency",
            "included_digitals": "included_digitals",
            "included_prints": "included_prints",
            "deposit_percent": "deposit_percent",
            "turnaround_days": "turnaround_days",
            "buffer_min": "buffer_min", "description": "description",
            "active": "active"})
        if args.price is not None:
            package = service.get_package(args.package_id)
            values["price_cents"] = _money(
                args.price,
                values.get("currency") or package["currency"])
        return service.update_package(args.package_id, **values)
    if cmd == "package-deactivate":
        return service.deactivate_package(args.package_id)
    if cmd == "package-delete":
        return service.delete_package(args.package_id)
    if cmd == "addon-add":
        package = service.get_package(args.package_id)
        return service.add_package_addon(
            args.package_id, args.name,
            _money(args.price, package["currency"]))
    if cmd == "addon-list":
        return service.list_package_addons(args.package_id)
    if cmd == "addon-edit":
        values = _collect(args, {"name": "name", "active": "active"})
        if args.price is not None:
            addon = service.store.require("package_addons",
                                          args.addon_id, "addon")
            package = service.get_package(addon["package_id"])
            values["price_cents"] = _money(args.price,
                                           package["currency"])
        return service.update_package_addon(args.addon_id, **values)
    if cmd == "addon-delete":
        return service.delete_package_addon(args.addon_id)

    if cmd == "space-add":
        return service.add_space(args.name, args.space_type,
                                 args.capacity, args.notes)
    if cmd == "space-list":
        return service.list_spaces(args.include_inactive)
    if cmd == "space-edit":
        return service.update_space(args.space_id, **_collect(args, {
            "name": "name", "space_type": "space_type",
            "capacity": "capacity", "notes": "notes",
            "active": "active"}))
    if cmd == "space-deactivate":
        return service.deactivate_space(args.space_id)
    if cmd == "space-delete":
        return service.delete_space(args.space_id)

    if cmd == "gear-add":
        return service.add_gear(
            args.name, category=args.category, serial=args.serial,
            status=args.status, maintenance_until=args.maintenance_until,
            replacement_cents=_money(args.replacement, currency),
            assigned_photographer_id=args.assigned_photographer_id,
            notes=args.notes)
    if cmd == "gear-list":
        return service.list_gear(args.include_inactive, args.status)
    if cmd == "gear-edit":
        values = _collect(args, {
            "name": "name", "category": "category", "serial": "serial",
            "status": "status",
            "maintenance_until": "maintenance_until",
            "assigned_photographer_id": "assigned_photographer_id",
            "notes": "notes", "active": "active"})
        if args.replacement is not None:
            values["replacement_cents"] = _money(args.replacement,
                                                 currency)
        return service.update_gear(args.gear_id, **values)
    if cmd == "gear-deactivate":
        return service.deactivate_gear(args.gear_id)
    if cmd == "gear-delete":
        return service.delete_gear(args.gear_id)
    if cmd == "gear-reserve":
        return service.reserve_gear(args.booking_id, args.gear_id)
    if cmd == "gear-reservations":
        return service.list_booking_gear(args.booking_id, args.gear_id)
    if cmd == "gear-checkout":
        return service.checkout_gear(args.link_id)
    if cmd == "gear-return":
        fee = None
        if args.damage_fee is not None:
            link = service.store.require("booking_gear", args.link_id,
                                         "gear reservation")
            booking = service.get_booking(link["booking_id"])
            fee = _money(args.damage_fee, booking["currency"])
        return service.return_gear(args.link_id, args.condition, fee)
    if cmd == "gear-cancel-reservation":
        return service.cancel_gear_reservation(args.link_id)

    if cmd == "booking-add":
        booking_currency = args.currency
        if booking_currency is None and args.package_id is not None:
            booking_currency = service.get_package(
                args.package_id)["currency"]
        booking_currency = booking_currency or currency
        return service.add_booking(
            args.client_id, photographer_id=args.photographer_id,
            package_id=args.package_id, space_id=args.space_id,
            shoot_date=args.shoot_date, start=args.start,
            duration_min=args.duration_min, buffer_min=args.buffer_min,
            travel_min=args.travel_min, location_type=args.location_type,
            location=args.location, status=args.status,
            price_cents=(_money(args.price, booking_currency)
                         if args.price is not None else None),
            currency=args.currency,
            deposit_cents=(_money(args.deposit, booking_currency)
                           if args.deposit is not None else None),
            turnaround_days=args.turnaround_days, notes=args.notes,
            weather_hold=args.weather_hold, travel_km=args.travel_km,
            travel_fee_cents=(_money(args.travel_fee, booking_currency)
                              if args.travel_fee is not None else None))
    if cmd == "booking-list":
        return service.list_bookings(args.status, args.client_id,
                                     args.photographer_id,
                                     args.date_from, args.date_to)
    if cmd == "booking-show":
        booking = service.get_booking(args.booking_id)
        booking["balance"] = service.booking_balance(args.booking_id)
        booking["addons"] = service.list_booking_addons(args.booking_id)
        booking["gear"] = service.list_booking_gear(
            booking_id=args.booking_id)
        booking["staff"] = service.list_assignments(
            booking_id=args.booking_id)
        return booking
    if cmd == "booking-edit":
        booking = service.get_booking(args.booking_id)
        values = _collect(args, {
            "photographer_id": "photographer_id",
            "package_id": "package_id", "space_id": "space_id",
            "shoot_date": "shoot_date", "start": "start",
            "duration_min": "duration_min", "buffer_min": "buffer_min",
            "travel_min": "travel_min", "travel_km": "travel_km",
            "location_type": "location_type", "location": "location",
            "turnaround_days": "turnaround_days",
            "weather_hold": "weather_hold", "notes": "notes"})
        for flag, key in (("price", "price_cents"),
                          ("deposit", "deposit_cents"),
                          ("travel_fee", "travel_fee_cents")):
            if getattr(args, flag) is not None:
                values[key] = _money(getattr(args, flag),
                                     booking["currency"])
        return service.update_booking(args.booking_id, **values)
    if cmd == "booking-delete":
        return service.delete_booking(args.booking_id)
    if cmd == "booking-status":
        return service.set_booking_status(args.booking_id, args.status,
                                          args.on_date, args.reason)
    if cmd == "booking-cancel":
        return service.cancel_booking(args.booking_id, args.on_date,
                                      args.reason)
    if cmd == "booking-reschedule":
        return service.reschedule_booking(args.booking_id, args.new_date,
                                          args.start, args.reason)
    if cmd == "booking-recurring":
        return service.add_recurring_bookings(
            args.client_id, args.photographer_id, args.package_id,
            args.first_date, start=args.start,
            occurrences=args.occurrences,
            interval_days=args.interval_days, space_id=args.space_id,
            location_type=args.location_type, location=args.location)
    if cmd == "booking-weather-hold":
        return service.set_weather_hold(args.booking_id, args.hold,
                                        args.new_date)
    if cmd == "booking-proof":
        return service.record_proof_selection(
            args.booking_id, args.proof_total, args.proof_selected)
    if cmd == "booking-addon-add":
        booking = service.get_booking(args.booking_id)
        return service.add_booking_addon(
            args.booking_id, args.name,
            _money(args.price, booking["currency"]), args.quantity,
            args.addon_id)
    if cmd == "booking-addons":
        return service.list_booking_addons(args.booking_id)
    if cmd == "booking-addon-delete":
        return service.delete_booking_addon(args.addon_row_id)
    if cmd == "booking-balance":
        return service.booking_balance(args.booking_id)
    if cmd == "booking-sign":
        return service.sign_booking_flags(
            args.booking_id, contract=args.contract,
            model_release=args.model_release,
            minor_consent=args.minor_consent,
            print_release=args.print_release)

    if cmd == "waitlist-add":
        return service.add_waitlist(
            args.client_id, package_id=args.package_id,
            photographer_id=args.photographer_id, space_id=args.space_id,
            preferred_date=args.preferred_date, start=args.start,
            notes=args.notes)
    if cmd == "waitlist-list":
        return service.list_waitlist(args.status)
    if cmd == "waitlist-edit":
        return service.update_waitlist(args.waitlist_id, **_collect(
            args, {"status": "status",
                   "preferred_date": "preferred_date",
                   "notes": "notes"}))
    if cmd == "waitlist-convert":
        return service.convert_waitlist(
            args.waitlist_id, args.shoot_date, args.start,
            args.photographer_id, args.space_id)
    if cmd == "waitlist-delete":
        return service.delete_waitlist(args.waitlist_id)

    if cmd == "order-add":
        order_currency = args.currency
        if order_currency is None and args.booking_id is not None:
            order_currency = service.get_booking(
                args.booking_id)["currency"]
        order_currency = order_currency or currency
        return service.add_order(
            args.client_id, booking_id=args.booking_id,
            product_type=args.product_type, description=args.description,
            quantity=args.quantity,
            unit_price_cents=_money(args.unit_price, order_currency),
            lab_cost_cents=_money(args.lab_cost, order_currency),
            currency=args.currency, vendor=args.vendor,
            status=args.status, notes=args.notes)
    if cmd == "order-list":
        return service.list_orders(args.status, args.client_id,
                                   args.booking_id)
    if cmd == "order-show":
        return service.get_order(args.order_id)
    if cmd == "order-status":
        return service.set_order_status(args.order_id, args.status,
                                        args.tracking, args.on_date)
    if cmd == "order-edit":
        order = service.get_order(args.order_id)
        values = _collect(args, {
            "product_type": "product_type",
            "description": "description", "quantity": "quantity",
            "vendor": "vendor", "tracking": "tracking",
            "notes": "notes"})
        if args.unit_price is not None:
            values["unit_price_cents"] = _money(args.unit_price,
                                                order["currency"])
        if args.lab_cost is not None:
            values["lab_cost_cents"] = _money(args.lab_cost,
                                              order["currency"])
        return service.update_order(args.order_id, **values)
    if cmd == "order-delete":
        return service.delete_order(args.order_id)

    if cmd == "payment-schedule":
        return service.payment_schedule(
            args.booking_id, args.deposit_percent, args.installments,
            args.replace_unpaid)
    if cmd == "payment-add":
        payment_currency = args.currency
        if payment_currency is None and args.booking_id is not None:
            payment_currency = service.get_booking(
                args.booking_id)["currency"]
        if payment_currency is None and args.order_id is not None:
            payment_currency = service.get_order(
                args.order_id)["currency"]
        return service.add_payment(
            _money(args.amount, payment_currency or currency),
            booking_id=args.booking_id, client_id=args.client_id,
            order_id=args.order_id, kind=args.kind,
            currency=args.currency, method=args.method,
            status=args.status, due_date=args.due_date,
            paid_date=args.paid_date, notes=args.notes)
    if cmd == "payment-record":
        return service.record_payment(args.payment_id, args.paid_date,
                                      args.method)
    if cmd == "payment-list":
        return service.list_payments(args.booking_id, args.client_id,
                                     args.status)
    if cmd == "payment-edit":
        values = _collect(args, {"due_date": "due_date",
                                 "method": "method", "kind": "kind",
                                 "notes": "notes"})
        if args.amount is not None:
            payment = service.store.require("payments",
                                            args.payment_id, "payment")
            values["amount_cents"] = _money(args.amount,
                                            payment["currency"])
        return service.update_payment(args.payment_id, **values)
    if cmd == "payment-void":
        return service.void_payment(args.payment_id)
    if cmd == "payment-delete":
        return service.delete_payment(args.payment_id)
    if cmd == "refund-add":
        refund_currency = args.currency
        if refund_currency is None and args.booking_id is not None:
            refund_currency = service.get_booking(
                args.booking_id)["currency"]
        refund_currency = refund_currency or currency
        return service.add_refund(
            _money(args.amount, refund_currency),
            booking_id=args.booking_id, client_id=args.client_id,
            currency=refund_currency, method=args.method,
            paid_date=args.paid_date, reason=args.reason,
            override=args.override)
    if cmd == "tip-add":
        booking = service.get_booking(args.booking_id)
        return service.add_tip(
            args.booking_id, _money(args.amount, booking["currency"]),
            args.method, args.paid_date)

    if cmd == "giftcard-add":
        return service.add_gift_card(
            _money(args.amount, args.currency or currency),
            code=args.code, currency=args.currency,
            expires_date=args.expires_date, purchaser=args.purchaser,
            recipient=args.recipient, client_id=args.client_id,
            method=args.method,
            record_payment=not args.no_record_payment)
    if cmd == "giftcard-list":
        return service.list_gift_cards(args.status)
    if cmd == "giftcard-show":
        return service.get_gift_card(args.gift_card_id, args.code)
    if cmd == "giftcard-redeem":
        card = service.get_gift_card(code=args.code)
        return service.redeem_gift_card(
            args.code, _money(args.amount, card["currency"]),
            booking_id=args.booking_id,
            idempotency_key=args.idempotency_key)
    if cmd == "giftcard-void":
        return service.void_gift_card(args.gift_card_id)
    if cmd == "giftcard-ledger":
        return service.gift_card_ledger(args.gift_card_id)

    if cmd == "pack-add":
        return service.add_pack(
            args.client_id, args.total_credits, name=args.name,
            price_cents=_money(args.price, args.currency or currency),
            currency=args.currency, expires_date=args.expires_date,
            method=args.method,
            record_payment=not args.no_record_payment)
    if cmd == "pack-list":
        return service.list_packs(args.client_id, args.status)
    if cmd == "pack-show":
        return service.get_pack(args.pack_id)
    if cmd == "pack-use":
        return service.use_pack_credit(
            args.pack_id, booking_id=args.booking_id,
            credits=args.credits, idempotency_key=args.idempotency_key)
    if cmd == "pack-refund-credit":
        return service.refund_pack_credit(
            args.pack_id, credits=args.credits,
            booking_id=args.booking_id,
            idempotency_key=args.idempotency_key)
    if cmd == "pack-void":
        return service.void_pack(args.pack_id)
    if cmd == "pack-ledger":
        return service.pack_ledger(args.pack_id)

    if cmd == "invoice-create":
        invoice_currency = args.currency
        if invoice_currency is None and args.booking_id is not None:
            invoice_currency = service.get_booking(
                args.booking_id)["currency"]
        invoice_currency = invoice_currency or currency
        lines = []
        for raw in args.line:
            parts = [part.strip() for part in raw.split("|")]
            if len(parts) != 3:
                raise PhotoError(
                    "invoice line must be 'description|quantity|"
                    f"unit price': {raw}", "VALIDATION")
            try:
                quantity = int(parts[1])
            except ValueError:
                raise PhotoError(
                    f"invoice line quantity must be an integer: {raw}",
                    "VALIDATION") from None
            lines.append({
                "description": parts[0], "quantity": quantity,
                "unit_cents": _money(parts[2], invoice_currency)})
        return service.create_invoice(
            args.client_id, lines, booking_id=args.booking_id,
            currency=args.currency, issued_date=args.issued_date,
            due_date=args.due_date, vat_bps=args.vat_bps,
            notes=args.notes)
    if cmd == "invoice-list":
        return service.list_invoices(args.status, args.client_id)
    if cmd == "invoice-show":
        return service.get_invoice(args.invoice_id)
    if cmd == "invoice-status":
        return service.set_invoice_status(
            args.invoice_id, args.status,
            record_payment=not args.no_record_payment,
            method=args.method)

    if cmd == "contract-add":
        return service.add_contract(
            args.client_id, kind=args.kind, booking_id=args.booking_id,
            status=args.status, signed_date=args.signed_date,
            notes=args.notes)
    if cmd == "contract-list":
        return service.list_contracts(args.booking_id, args.client_id)
    if cmd == "contract-status":
        return service.set_contract_status(args.contract_id, args.status,
                                           args.signed_date)
    if cmd == "contract-delete":
        return service.delete_contract(args.contract_id)

    if cmd == "staff-assign":
        booking = service.get_booking(args.booking_id)
        return service.assign_staff(
            args.booking_id, args.photographer_id, role=args.role,
            flat_fee_cents=_money(args.flat_fee, booking["currency"]),
            hourly_rate_cents=_money(args.hourly_rate,
                                     booking["currency"]),
            hours_minutes=args.hours_minutes, notes=args.notes)
    if cmd == "assignments":
        return service.list_assignments(args.booking_id,
                                        args.photographer_id,
                                        args.status)
    if cmd == "assignment-edit":
        values = _collect(args, {"role": "role", "status": "status",
                                 "hours_minutes": "hours_minutes",
                                 "notes": "notes"})
        if args.flat_fee is not None or args.hourly_rate is not None:
            assignment = service.store.require(
                "booking_staff", args.assignment_id, "assignment")
            if args.flat_fee is not None:
                values["flat_fee_cents"] = _money(
                    args.flat_fee, assignment["currency"])
            if args.hourly_rate is not None:
                values["hourly_rate_cents"] = _money(
                    args.hourly_rate, assignment["currency"])
        return service.update_assignment(args.assignment_id, **values)
    if cmd == "assignment-delete":
        return service.delete_assignment(args.assignment_id)
    if cmd == "payroll":
        return {"commission": service.payroll(args.date_from,
                                              args.date_to),
                "assignments": service.staff_payroll(args.date_from,
                                                     args.date_to)}

    if cmd == "expense-add":
        expense_currency = args.currency
        if expense_currency is None and args.booking_id is not None:
            expense_currency = service.get_booking(
                args.booking_id)["currency"]
        return service.add_expense(
            args.category,
            _money(args.amount, expense_currency or currency),
            expense_date=args.expense_date,
            description=args.description, vendor=args.vendor,
            booking_id=args.booking_id,
            photographer_id=args.photographer_id,
            currency=args.currency, vat_bps=args.vat_bps,
            receipt_ref=args.receipt_ref, notes=args.notes)
    if cmd == "expense-list":
        return service.list_expenses(args.category, args.booking_id,
                                     args.date_from, args.date_to)
    if cmd == "expense-edit":
        values = _collect(args, {
            "category": "category", "description": "description",
            "vendor": "vendor", "vat_bps": "vat_bps",
            "expense_date": "expense_date",
            "receipt_ref": "receipt_ref", "notes": "notes"})
        if args.amount is not None:
            expense = service.store.require("expenses",
                                            args.expense_id, "expense")
            values["amount_cents"] = _money(args.amount,
                                            expense["currency"])
        return service.update_expense(args.expense_id, **values)
    if cmd == "expense-delete":
        return service.delete_expense(args.expense_id)

    if cmd == "report":
        name = args.name
        if name == "summary":
            return reports.summary()
        if name == "upcoming":
            return reports.upcoming(args.days)
        if name == "pipeline":
            return reports.pipeline()
        if name == "overdue":
            return reports.overdue()
        if name == "balances":
            return reports.outstanding_balances()
        if name == "revenue-month":
            return reports.revenue_by_month()
        if name == "revenue-package":
            return reports.revenue_by_package()
        if name == "revenue-photographer":
            return reports.revenue_by_photographer()
        if name == "conversion":
            return reports.conversion()
        if name == "sla":
            return reports.turnaround_sla()
        if name == "utilization":
            return reports.utilization(args.date_from, args.date_to)
        if name == "orders":
            return reports.orders_summary()
        if name == "leads":
            return reports.lead_pipeline()
        if name == "gear":
            return reports.gear_alerts()
        if name == "expenses":
            return reports.expenses_summary(args.date_from, args.date_to)
        if name == "profit":
            return reports.profit(args.date_from, args.date_to)

    if cmd.startswith("export-"):
        entity = cmd[len("export-"):]
        text = getattr(io_csv, f"export_{entity}")(service)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            return {"exported": entity, "file": args.out,
                    "bytes": len(text.encode("utf-8"))}
        print(text, end="")
        return None
    if cmd.startswith("import-"):
        entity = cmd[len("import-"):]
        with open(args.file, encoding="utf-8-sig") as fh:
            text = fh.read()
        return getattr(io_csv, f"import_{entity}")(
            service, text, skip_duplicates=args.skip_duplicates)
    if cmd == "backup":
        text = io_csv.backup(service)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            return {"backup": args.out,
                    "bytes": len(text.encode("utf-8"))}
        print(text)
        return None
    if cmd == "restore":
        with open(args.file, encoding="utf-8") as fh:
            return io_csv.restore(service, fh.read(),
                                  confirm_wipe=args.yes)
    raise PhotoError(f"unknown command: {cmd}", "VALIDATION")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        service = PhotoService(args.db)
    except PhotoError as exc:
        print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    try:
        result = _dispatch(service, args)
    except PhotoError as exc:
        print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error [IO]: {exc}", file=sys.stderr)
        return 1
    finally:
        service.close()
    if result is not None and args.command != "serve":
        _print(result, getattr(args, "json", False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
