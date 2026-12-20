"""Command-line interface for PhysioDesk Pro.

Money arguments are integer agorot, gross (VAT included):
``--price-agorot 25000`` means 250.00 NIS including 18% VAT.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, timedelta

from . import reports
from .errors import PhysioError
from .io_csv import export_csv, export_snapshot, import_csv, import_snapshot
from .services import PhysioService
from .store import TABLES, Store


def fmt_agorot(agorot) -> str:
    """Format integer agorot as e.g. ``1,234.56 NIS``."""
    if agorot is None:
        return "-"
    sign = "-" if agorot < 0 else ""
    whole, fraction = divmod(abs(agorot), 100)
    return f"{sign}{whole:,}.{fraction:02d} NIS"


def _fmt_value(key, value) -> str:
    if value is None:
        return "-"
    if key.endswith("_agorot") and isinstance(value, int):
        return f"{fmt_agorot(value)} ({value})"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def print_rows(rows, empty="No records found.") -> None:
    if not rows:
        print(empty)
        return
    for row in rows:
        print(" | ".join(f"{key}={_fmt_value(key, value)}"
                         for key, value in row.items()))


def print_value(value, indent=0) -> None:
    prefix = "  " * indent
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                print(f"{prefix}{key}:")
                print_value(item, indent + 1)
            else:
                print(f"{prefix}{key}: {_fmt_value(key, item)}")
    elif isinstance(value, list):
        if not value:
            print(f"{prefix}(none)")
        for item in value:
            if isinstance(item, dict):
                print(prefix + " | ".join(
                    f"{key}={_fmt_value(key, val)}"
                    for key, val in item.items()
                    if not isinstance(val, (dict, list))))
                for key, val in item.items():
                    if isinstance(val, (dict, list)) and val:
                        print(f"{prefix}  {key}:")
                        print_value(val, indent + 2)
            else:
                print(f"{prefix}{item}")
    else:
        print(f"{prefix}{value}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="physiodesk",
        description="PhysioDesk Pro - local physiotherapy clinic management. "
                    "Money is integer agorot, gross (VAT included).")
    parser.add_argument("--db", default="physiodesk.db",
                        help="SQLite database file (default physiodesk.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Seed fictional demo data into an empty database")
    sub.add_parser("dashboard", help="Show headline numbers for today")

    serve = sub.add_parser("serve", help="Start the local web dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--token", default=None,
                       help="Access token (generated and printed if omitted)")

    patient = sub.add_parser("add-patient")
    patient.add_argument("--name", required=True)
    patient.add_argument("--phone", default="")
    patient.add_argument("--birth-year", type=int)
    patient.add_argument("--referring-doctor", default="")
    patient.add_argument("--insurer", default="")
    patient.add_argument("--contraindications", default="")
    patient.add_argument("--notes", default="")
    patients = sub.add_parser("list-patients")
    patients.add_argument("--search", default="")
    patients.add_argument("--active-only", action="store_true")

    therapist = sub.add_parser("add-therapist")
    therapist.add_argument("--name", required=True)
    therapist.add_argument("--license-no", default="")
    therapist.add_argument("--specialties", default="")
    therapist.add_argument("--working-hours", default=None,
                           help='JSON, e.g. {"6":"08:00-18:00","0":"08:00-18:00"}'
                                " (0=Monday ... 6=Sunday)")
    sub.add_parser("list-therapists")

    room = sub.add_parser("add-room")
    room.add_argument("--name", required=True)
    room.add_argument("--equipment", default="")
    sub.add_parser("list-rooms")

    treatment = sub.add_parser("add-treatment")
    treatment.add_argument("--name", required=True)
    treatment.add_argument("--duration-min", type=int, required=True)
    treatment.add_argument("--price-agorot", type=int, required=True)
    treatment.add_argument("--no-room", action="store_true")
    treatment.add_argument("--equipment", default="")
    sub.add_parser("list-treatments")

    plan = sub.add_parser("add-plan")
    plan.add_argument("--patient-id", type=int, required=True)
    plan.add_argument("--diagnosis", required=True)
    plan.add_argument("--prescribed-sessions", type=int, required=True)
    plan.add_argument("--therapist-id", type=int)
    plan.add_argument("--goals", default="")
    plan.add_argument("--intake-pain", type=int)
    plan.add_argument("--goal-pain", type=int)
    plan.add_argument("--intake-rom-deg", type=int)
    plan.add_argument("--goal-rom-deg", type=int)
    plan.add_argument("--started-on")
    plan.add_argument("--expires-on")
    plans = sub.add_parser("list-plans")
    plans.add_argument("--patient-id", type=int)
    plans.add_argument("--status")
    outcome = sub.add_parser("record-outcome")
    outcome.add_argument("--plan-id", type=int, required=True)
    outcome.add_argument("--pain", type=int)
    outcome.add_argument("--rom-deg", type=int)
    plan_status = sub.add_parser("plan-status")
    plan_status.add_argument("--plan-id", type=int, required=True)
    plan_status.add_argument("--status", required=True,
                             choices=["active", "completed", "cancelled"])

    book = sub.add_parser("book")
    book.add_argument("--patient-id", type=int, required=True)
    book.add_argument("--therapist-id", type=int, required=True)
    book.add_argument("--treatment-type-id", type=int, required=True)
    book.add_argument("--room-id", type=int)
    book.add_argument("--plan-id", type=int)
    book.add_argument("--start", required=True, help='"YYYY-MM-DD HH:MM"')
    book.add_argument("--notes", default="")
    book.add_argument("--ignore-working-hours", action="store_true")
    appointments = sub.add_parser("list-appointments")
    appointments.add_argument("--from", dest="date_from")
    appointments.add_argument("--to", dest="date_to")
    appointments.add_argument("--status")
    appointments.add_argument("--patient-id", type=int)
    appointments.add_argument("--therapist-id", type=int)
    for name in ("check-in", "no-show"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--appointment-id", type=int, required=True)
        if name == "no-show":
            cmd.add_argument("--fee-agorot", type=int)
    complete = sub.add_parser("complete")
    complete.add_argument("--appointment-id", type=int, required=True)
    complete.add_argument("--package-id", type=int)
    complete.add_argument("--no-charge", action="store_true")
    complete.add_argument("--due-on")
    cancel = sub.add_parser("cancel")
    cancel.add_argument("--appointment-id", type=int, required=True)
    cancel.add_argument("--fee-agorot", type=int)
    reschedule = sub.add_parser("reschedule")
    reschedule.add_argument("--appointment-id", type=int, required=True)
    reschedule.add_argument("--start", required=True)

    note = sub.add_parser("add-note")
    note.add_argument("--appointment-id", type=int, required=True)
    note.add_argument("--subjective", default="")
    note.add_argument("--objective", default="")
    note.add_argument("--assessment", default="")
    note.add_argument("--plan", default="")
    note.add_argument("--pain-before", type=int)
    note.add_argument("--pain-after", type=int)
    note.add_argument("--rom-deg", type=int)
    note.add_argument("--exercises-prescribed", default="")
    note.add_argument("--adherence-pct", type=int)
    notes = sub.add_parser("list-notes")
    notes.add_argument("--appointment-id", type=int)
    notes.add_argument("--patient-id", type=int)

    package = sub.add_parser("buy-package")
    package.add_argument("--patient-id", type=int, required=True)
    package.add_argument("--name", required=True)
    package.add_argument("--total-sessions", type=int, required=True)
    package.add_argument("--price-agorot", type=int, required=True)
    package.add_argument("--treatment-type-id", type=int)
    package.add_argument("--expires-on")
    packages = sub.add_parser("list-packages")
    packages.add_argument("--patient-id", type=int)

    charge = sub.add_parser("charge")
    charge.add_argument("--patient-id", type=int, required=True)
    charge.add_argument("--description", required=True)
    charge.add_argument("--gross-agorot", type=int, required=True)
    charge.add_argument("--due-on")
    charges = sub.add_parser("list-charges")
    charges.add_argument("--patient-id", type=int)
    charges.add_argument("--status")
    for name in ("pay", "refund"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--charge-id", type=int, required=True)
        cmd.add_argument("--amount-agorot", type=int, required=True)
        cmd.add_argument("--method", default="cash")
        cmd.add_argument("--note", default="")
    void = sub.add_parser("void-charge")
    void.add_argument("--charge-id", type=int, required=True)

    claim = sub.add_parser("create-claim")
    claim.add_argument("--plan-id", type=int, required=True)
    claim.add_argument("--sessions-approved", type=int, required=True)
    claim.add_argument("--insurer", default="")
    claim.add_argument("--rate-agorot", type=int, default=0)
    claim.add_argument("--copay-agorot", type=int, default=0)
    claim.add_argument("--reference", default="")
    claims = sub.add_parser("list-claims")
    claims.add_argument("--status")
    claim_status = sub.add_parser("claim-status")
    claim_status.add_argument("--claim-id", type=int, required=True)
    claim_status.add_argument("--status", required=True)

    exercise = sub.add_parser("add-exercise")
    exercise.add_argument("--name", required=True)
    exercise.add_argument("--description", default="")
    exercise.add_argument("--body-area", default="")
    sub.add_parser("list-exercises")
    program = sub.add_parser("assign-program")
    program.add_argument("--patient-id", type=int, required=True)
    program.add_argument("--name", required=True)
    program.add_argument("--plan-id", type=int)
    program.add_argument("--items", required=True,
                         help='JSON list, e.g. [{"exercise_id":1,"sets":3,'
                              '"reps":12,"frequency_per_week":5}]')
    programs = sub.add_parser("list-programs")
    programs.add_argument("--patient-id", type=int)
    adherence = sub.add_parser("log-adherence")
    adherence.add_argument("--program-item-id", type=int, required=True)
    adherence.add_argument("--date", required=True)
    adherence.add_argument("--done-sessions", type=int, required=True)
    adherence.add_argument("--prescribed-sessions", type=int, required=True)

    waitlist = sub.add_parser("waitlist-add")
    waitlist.add_argument("--patient-id", type=int, required=True)
    waitlist.add_argument("--treatment-type-id", type=int, required=True)
    waitlist.add_argument("--preferred-date", required=True)
    waitlist.add_argument("--therapist-id", type=int)
    waitlist.add_argument("--notes", default="")
    waitlist_list = sub.add_parser("list-waitlist")
    waitlist_list.add_argument("--status", default="waiting")
    promote = sub.add_parser("waitlist-promote")
    promote.add_argument("--waitlist-id", type=int, required=True)
    promote.add_argument("--start", required=True)
    promote.add_argument("--therapist-id", type=int, required=True)
    promote.add_argument("--room-id", type=int)
    promote.add_argument("--plan-id", type=int)

    report = sub.add_parser("report")
    report.add_argument("name", choices=[
        "dashboard", "revenue", "revenue-by-month", "arrears",
        "utilization", "no-show", "plan-outcomes", "package-liability",
        "claims", "recall", "plans-expiring", "adherence", "statement"])
    report.add_argument("--from", dest="date_from")
    report.add_argument("--to", dest="date_to")
    report.add_argument("--patient-id", type=int)
    report.add_argument("--days", type=int, default=14)

    export = sub.add_parser("export-csv")
    export.add_argument("--table", required=True, choices=TABLES)
    export.add_argument("--out")
    import_cmd = sub.add_parser("import-csv")
    import_cmd.add_argument("--table", required=True, choices=TABLES)
    import_cmd.add_argument("--file", required=True)
    snapshot_out = sub.add_parser("export-snapshot")
    snapshot_out.add_argument("--out")
    snapshot_in = sub.add_parser("import-snapshot")
    snapshot_in.add_argument("--file", required=True)
    return parser


def _read_file(path) -> str:
    try:
        # utf-8-sig accepts files with or without a UTF-8 BOM
        # (spreadsheets commonly write one).
        with open(path, encoding="utf-8-sig") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise PhysioError(f"Cannot read {path}: {exc}") from exc


def _write_output(text, out) -> None:
    if out:
        try:
            with open(out, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        except OSError as exc:
            raise PhysioError(f"Cannot write {out}: {exc}") from exc
        print(f"Wrote {out}")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _run_report(store, args) -> None:
    today = date.today()
    date_from = args.date_from or (today - timedelta(days=30)).isoformat()
    date_to = args.date_to or today.isoformat()
    if args.name == "dashboard":
        print_value(reports.dashboard(store))
    elif args.name == "revenue":
        print_value(reports.revenue(store, args.date_from, args.date_to))
    elif args.name == "revenue-by-month":
        print_rows(reports.revenue_by_month(store))
    elif args.name == "arrears":
        print_value(reports.arrears(store))
    elif args.name == "utilization":
        print_rows(reports.therapist_utilization(store, date_from, date_to))
    elif args.name == "no-show":
        print_value(reports.no_show_report(store, args.date_from, args.date_to))
    elif args.name == "plan-outcomes":
        print_value(reports.plan_outcomes(store))
    elif args.name == "package-liability":
        print_value(reports.package_liability(store))
    elif args.name == "claims":
        print_value(reports.claims_summary(store))
    elif args.name == "recall":
        print_rows(reports.recall_list(store, no_visit_days=args.days),
                   empty="No patients due for recall.")
    elif args.name == "plans-expiring":
        print_rows(reports.plans_expiring(store, within_days=args.days),
                   empty="No plans expiring soon.")
    elif args.name == "adherence":
        print_rows(reports.adherence_summary(store, args.patient_id))
    elif args.name == "statement":
        if args.patient_id is None:
            raise PhysioError("report statement requires --patient-id.")
        print_value(reports.patient_statement(store, args.patient_id))


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        with Store(args.db) as store:
            service = PhysioService(store)
            command = args.command
            if command == "demo":
                counts = service.seed_demo()
                print(f"Demo data seeded into {args.db}:")
                print_value(counts)
            elif command == "dashboard":
                print_value(reports.dashboard(store))
            elif command == "serve":
                from .web import serve
                serve(store, host=args.host, port=args.port, token=args.token)
            elif command == "add-patient":
                print(f"patient_id={service.add_patient(
                    args.name, phone=args.phone, birth_year=args.birth_year,
                    referring_doctor=args.referring_doctor,
                    insurer=args.insurer,
                    contraindications=args.contraindications,
                    notes=args.notes)}")
            elif command == "list-patients":
                print_rows(service.list_patients(
                    active_only=args.active_only, search=args.search))
            elif command == "add-therapist":
                print(f"therapist_id={service.add_therapist(
                    args.name, license_no=args.license_no,
                    specialties=args.specialties,
                    working_hours=args.working_hours)}")
            elif command == "list-therapists":
                print_rows(service.list_therapists())
            elif command == "add-room":
                print(f"room_id={service.add_room(args.name, args.equipment)}")
            elif command == "list-rooms":
                print_rows(service.list_rooms())
            elif command == "add-treatment":
                print(f"treatment_type_id={service.add_treatment_type(
                    args.name, args.duration_min, args.price_agorot,
                    requires_room=not args.no_room,
                    equipment=args.equipment)}")
            elif command == "list-treatments":
                print_rows(service.list_treatment_types())
            elif command == "add-plan":
                print(f"plan_id={service.add_plan(
                    args.patient_id, args.diagnosis, args.prescribed_sessions,
                    therapist_id=args.therapist_id, goals=args.goals,
                    intake_pain=args.intake_pain, goal_pain=args.goal_pain,
                    intake_rom_deg=args.intake_rom_deg,
                    goal_rom_deg=args.goal_rom_deg,
                    started_on=args.started_on, expires_on=args.expires_on)}")
            elif command == "list-plans":
                print_rows(service.list_plans(args.patient_id, args.status))
            elif command == "record-outcome":
                print_value(service.record_outcome(
                    args.plan_id, pain=args.pain, rom_deg=args.rom_deg))
            elif command == "plan-status":
                service.set_plan_status(args.plan_id, args.status)
                print(f"plan {args.plan_id} -> {args.status}")
            elif command == "book":
                print(f"appointment_id={service.book_appointment(
                    args.patient_id, args.therapist_id, args.treatment_type_id,
                    args.start, room_id=args.room_id, plan_id=args.plan_id,
                    notes=args.notes,
                    enforce_working_hours=not args.ignore_working_hours)}")
            elif command == "list-appointments":
                print_rows(service.list_appointments(
                    date_from=args.date_from, date_to=args.date_to,
                    status=args.status, patient_id=args.patient_id,
                    therapist_id=args.therapist_id))
            elif command == "check-in":
                service.check_in(args.appointment_id)
                print(f"appointment {args.appointment_id} checked in")
            elif command == "complete":
                print_value(service.complete_appointment(
                    args.appointment_id, package_id=args.package_id,
                    create_charge=not args.no_charge, due_on=args.due_on))
            elif command == "cancel":
                print_value(service.cancel_appointment(
                    args.appointment_id, fee_agorot=args.fee_agorot))
            elif command == "no-show":
                print_value(service.mark_no_show(
                    args.appointment_id, fee_agorot=args.fee_agorot))
            elif command == "reschedule":
                service.reschedule_appointment(args.appointment_id, args.start)
                print(f"appointment {args.appointment_id} rescheduled")
            elif command == "add-note":
                print(f"session_note_id={service.add_session_note(
                    args.appointment_id, subjective=args.subjective,
                    objective=args.objective, assessment=args.assessment,
                    plan=args.plan, pain_before=args.pain_before,
                    pain_after=args.pain_after, rom_deg=args.rom_deg,
                    exercises_prescribed=args.exercises_prescribed,
                    adherence_pct=args.adherence_pct)}")
            elif command == "list-notes":
                print_rows(service.list_session_notes(
                    args.appointment_id, args.patient_id))
            elif command == "buy-package":
                print_value(service.buy_package(
                    args.patient_id, args.name, args.total_sessions,
                    args.price_agorot, treatment_type_id=args.treatment_type_id,
                    expires_on=args.expires_on))
            elif command == "list-packages":
                print_rows(service.list_packages(args.patient_id))
            elif command == "charge":
                print(f"charge_id={service.create_charge(
                    args.patient_id, args.description, args.gross_agorot,
                    due_on=args.due_on)}")
            elif command == "list-charges":
                print_rows(service.list_charges(args.patient_id, args.status))
            elif command == "pay":
                print(f"payment_id={service.record_payment(
                    args.charge_id, args.amount_agorot, method=args.method,
                    note=args.note)}")
            elif command == "refund":
                print(f"payment_id={service.record_refund(
                    args.charge_id, args.amount_agorot, method=args.method,
                    note=args.note)}")
            elif command == "void-charge":
                service.void_charge(args.charge_id)
                print(f"charge {args.charge_id} voided")
            elif command == "create-claim":
                print(f"claim_id={service.create_claim(
                    args.plan_id, args.sessions_approved, insurer=args.insurer,
                    rate_agorot=args.rate_agorot,
                    copay_agorot=args.copay_agorot,
                    reference=args.reference)}")
            elif command == "list-claims":
                print_rows(service.list_claims(status=args.status))
            elif command == "claim-status":
                print_value(service.set_claim_status(args.claim_id, args.status))
            elif command == "add-exercise":
                print(f"exercise_id={service.add_exercise(
                    args.name, description=args.description,
                    body_area=args.body_area)}")
            elif command == "list-exercises":
                print_rows(service.list_exercises())
            elif command == "assign-program":
                try:
                    items = json.loads(args.items)
                except ValueError:
                    raise PhysioError("--items must be a JSON list.") from None
                print(f"home_program_id={service.assign_home_program(
                    args.patient_id, args.name, items, plan_id=args.plan_id)}")
            elif command == "list-programs":
                print_value(service.list_home_programs(args.patient_id))
            elif command == "log-adherence":
                print(f"adherence_log_id={service.log_adherence(
                    args.program_item_id, args.date, args.done_sessions,
                    args.prescribed_sessions)}")
            elif command == "waitlist-add":
                print(f"waitlist_id={service.add_waitlist(
                    args.patient_id, args.treatment_type_id,
                    args.preferred_date, therapist_id=args.therapist_id,
                    notes=args.notes)}")
            elif command == "list-waitlist":
                print_rows(service.list_waitlist(status=args.status))
            elif command == "waitlist-promote":
                print(f"appointment_id={service.promote_waitlist(
                    args.waitlist_id, args.start, args.therapist_id,
                    room_id=args.room_id, plan_id=args.plan_id)}")
            elif command == "report":
                _run_report(store, args)
            elif command == "export-csv":
                _write_output(export_csv(store, args.table), args.out)
            elif command == "import-csv":
                count = import_csv(store, args.table, _read_file(args.file))
                print(f"Imported {count} row(s) into {args.table}.")
            elif command == "export-snapshot":
                _write_output(export_snapshot(store), args.out)
            elif command == "import-snapshot":
                counts = import_snapshot(store, _read_file(args.file))
                print("Snapshot imported:")
                print_value(counts)
            else:  # pragma: no cover - argparse restricts choices
                parser.error(f"Unknown command {command}")
    except PhysioError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except OverflowError as exc:
        # Out-of-range numeric input that reached SQLite/Python int
        # conversion: report cleanly instead of a traceback.
        print(f"Error: value out of range: {exc}", file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError) as exc:
        # e.g. database locked by another process, or the dashboard
        # port is already in use.
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
