"""Copies the staff list, visitors and bookings from the old Google Sheets into
Firestore. Used once, when moving to Firebase. The sheets are not changed.

    python scripts/move_from_sheets.py         shows what would be copied
    python scripts/move_from_sheets.py --yes   copies it

Needs: python -m pip install gspread truststore
.env holds the new Firebase settings and the old GOOGLE_* sheet settings.
Records already in Firestore are left alone, so it is safe to run again.
"""
import os
import sys

import truststore

truststore.inject_into_ssl()
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
os.chdir(os.path.dirname(HERE))

import app as gate  # noqa: E402
from sheets_store import get_sheets_store  # noqa: E402
from store import get_store, new_id  # noqa: E402


def iso_day(value):
    parsed = gate.parse_datetime(value)
    return parsed.date().isoformat() if parsed else ""


def text(row, key):
    return str(row.get(key) or "").strip()


def staff(row):
    email = text(row, "email").lower()
    return email, {
        "email": email,
        "name": text(row, "name") or email,
        "role": gate.normalize_role(row.get("role")),
        "department": text(row, "department") or gate.get_dept_from_email(email),
    }


def visitor(row):
    key = text(row, "id") or new_id()
    out = text(row, "out_time")
    record = {name: text(row, name) for name in (
        "date", "in_time", "mobile", "name", "designation", "company", "laptop", "to_meet",
        "department", "entered_by", "vehicle_number", "created_at")}
    record.update(
        id=key, date=iso_day(row.get("date")), pass_no=key[:8], purpose="", has_photo=False,
        inside=not out, out_time=out,
        # Older rows have no exit date: assume they left the day they came.
        out_date=(iso_day(out) or iso_day(row.get("date"))) if out else "")
    return key, record


def booking(row):
    key = text(row, "id") or new_id()
    return key, dict({name: text(row, name) for name in (
        "booking_time", "booked_by_email", "host_name", "host_department", "visitor_mobile",
        "visitor_name", "purpose", "status", "company", "vehicle_number", "created_at",
        "updated_at")}, id=key, visit_date=iso_day(row.get("booking_time")))


def main():
    really = "--yes" in sys.argv
    sheets, store = get_sheets_store(), get_store()
    print("Copying to Firebase project:", os.getenv("FIREBASE_PROJECT_ID"))
    for sheet, collection, convert in (
        ("Access", store.staff, staff),
        ("Visitors", store.visitors, visitor),
        ("Bookings", store.bookings, booking),
    ):
        added = there = 0
        for row in sheets.get_records(sheet):
            key, record = convert(row)
            if sheet == "Access" and (not key or not record["role"]):
                print("  Skipped a staff row without an email or a known role.")
                continue
            if collection.document(key).get(timeout=20).exists:
                there += 1
                continue
            added += 1
            if really:
                collection.document(key).create(record, timeout=20)
        print(f"{sheet}: {added} {'copied' if really else 'to copy'}, {there} already there")
    if not really:
        print("Nothing was changed. Add --yes to copy.")


if __name__ == "__main__":
    main()
