"""Everything the app saves, in Firestore (the Firebase database).

staff/{email}          who can sign in, and their role
visitors/{id}          one visit: entry, exit and who they met
photos/{visitor id}    the visitor's photo, kept apart so lists stay small
bookings/{id}          visitors announced in advance
counters/{date}        the last pass number used that day
backup/state           the nightly backup's key and last result (see backup.py)

Every save of a visit or booking sets `changed_at`; the backup goes by it.
"""
import os
import random
import threading
import time
import uuid
from datetime import datetime, timezone
from datetime import time as clock

import firebase_admin
from firebase_admin import credentials, firestore
from google.api_core import exceptions as google_exceptions
from google.auth.credentials import AnonymousCredentials
from google.cloud.firestore_v1.base_query import FieldFilter

from service_credentials import resolve_service_account

# A booking nobody used is closed at this time on its visit date.
CLOSING_TIME = clock(16, 55)
TIMEOUT = 12


class FirebaseConfigurationError(RuntimeError):
    pass


class AlreadyInside(Exception):
    def __init__(self, visitor):
        super().__init__("Visitor is already inside.")
        self.visitor = visitor


class DuplicateBooking(Exception):
    pass


class LastAdmin(Exception):
    pass


class ExitRefused(Exception):
    """The exit time given can't be right."""


class _TestCredential(credentials.Base):
    """Used only with the pretend Firebase on a developer's PC."""

    def get_credential(self):
        return AnonymousCredentials()


_app_lock = threading.Lock()


def using_emulator():
    return bool(os.getenv("FIRESTORE_EMULATOR_HOST")) and os.getenv("VERCEL") != "1"


def firebase_app():
    with _app_lock:
        try:
            return firebase_admin.get_app()
        except ValueError:
            pass
        project_id = os.getenv("FIREBASE_PROJECT_ID")
        options = {"projectId": project_id} if project_id else {}
        if using_emulator():
            return firebase_admin.initialize_app(_TestCredential(), options)
        _, source = resolve_service_account(
            [
                ("FIREBASE_SERVICE_ACCOUNT_JSON", "json"),
                ("FIREBASE_SERVICE_ACCOUNT_FILE", "file"),
                ("GOOGLE_SERVICE_ACCOUNT_JSON", "json"),
                ("GOOGLE_SERVICE_ACCOUNT_FILE", "file"),
                ("GOOGLE_APPLICATION_CREDENTIALS", "file"),
            ],
            FirebaseConfigurationError,
            "FIREBASE_SERVICE_ACCOUNT_FILE or FIREBASE_SERVICE_ACCOUNT_JSON must be configured.",
        )
        return firebase_admin.initialize_app(credentials.Certificate(source), options)


def utc_now():
    """Always the same length, so these sort correctly as text."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def booking_is_over(booking, now):
    visit_date = str(booking.get("visit_date") or "")
    today = now.date().isoformat()
    return visit_date < today or (
        visit_date == today and now.time().replace(tzinfo=None) >= CLOSING_TIME
    )


def _where(ref, field, op, value):
    return ref.where(filter=FieldFilter(field, op, value))


def _rows(query):
    return [snapshot.to_dict() for snapshot in query.stream(timeout=TIMEOUT)]


def _count(query):
    return int(query.count().get(timeout=TIMEOUT)[0][0].value)


class GatePassStore:
    def _save(self, change):
        """Runs `change` as one all-or-nothing save. If others are saving the
        same thing at that moment, waits a little and tries again."""
        for attempt in range(6):
            if attempt:
                time.sleep(random.uniform(0.05, 0.25) * attempt)
            try:
                return change(self.db.transaction())
            except google_exceptions.Aborted:
                continue
            except ValueError as error:
                # How the Firestore library reports that it ran out of tries.
                if not str(error).startswith("Failed to commit transaction"):
                    raise
        raise google_exceptions.Aborted("Too many people were saving at once.")

    def __init__(self, db):
        self.db = db
        self.staff = db.collection("staff")
        self.visitors = db.collection("visitors")
        self.photos = db.collection("photos")
        self.bookings = db.collection("bookings")
        self.counters = db.collection("counters")

    # --- Staff ---

    def get_staff(self, email):
        return self.staff.document(email).get(timeout=TIMEOUT).to_dict() if email else None

    def list_staff(self):
        return _rows(self.staff)

    def _change_staff(self, email, record):
        """Saves or removes one person, never leaving the app without an admin."""
        ref = self.staff.document(email)

        @firestore.transactional
        def run(tx):
            before = ref.get(transaction=tx).to_dict()
            if before and before.get("role") == "Admin" and (record or {}).get("role") != "Admin":
                admins = list(_where(self.staff, "role", "==", "Admin").stream(transaction=tx))
                if len(admins) < 2:
                    raise LastAdmin()
            if record is None:
                tx.delete(ref)
            else:
                tx.set(ref, record)
            return before

        return self._save(run)

    def save_staff(self, record):
        return self._change_staff(record["email"], record)

    def remove_staff(self, email):
        return self._change_staff(email, None)

    # --- Visitors ---

    def get_visitor(self, visitor_id):
        return self.visitors.document(visitor_id).get(timeout=TIMEOUT).to_dict()

    def visitors_inside(self):
        return _rows(_where(self.visitors, "inside", "==", True))

    def recent_visitors(self, limit=50):
        return _rows(
            self.visitors.order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit)
        )

    def visitors_between(self, start, end):
        """Visits that began from `start` to `end`, both as YYYY-MM-DD."""
        return _rows(_where(_where(self.visitors, "date", ">=", start), "date", "<=", end))

    def visitors_by_mobile(self, mobile):
        return _rows(_where(self.visitors, "mobile", "==", mobile))

    def count_visitors(self):
        return _count(self.visitors)

    def count_inside(self):
        return _count(_where(self.visitors, "inside", "==", True))

    def count_entries(self, day):
        return _count(_where(self.visitors, "date", "==", day))

    def count_exits(self, day):
        return _count(_where(self.visitors, "out_date", "==", day))

    def add_visitor(self, record, photo=None, allow_second=False):
        """Saves the visit, its photo and pass number, and closes the matching
        booking. All of it is saved, or none of it."""
        ref = self.visitors.document(record["id"])
        counter = self.counters.document(record["date"])
        same_mobile = _where(self.visitors, "mobile", "==", record["mobile"])
        booked = _where(self.bookings, "visitor_mobile", "==", record["mobile"])

        @firestore.transactional
        def run(tx):
            # Reads come first: Firestore refuses reads after a write.
            if not allow_second:
                for snapshot in _where(same_mobile, "inside", "==", True).stream(transaction=tx):
                    raise AlreadyInside(snapshot.to_dict())
            bookings = [
                b for b in _where(booked, "status", "==", "Pending").stream(transaction=tx)
                if b.get("visit_date") == record["date"]
            ]
            used = counter.get(transaction=tx).to_dict() or {}
            number = int(used.get("passes", 0)) + 1
            year, month, day = record["date"].split("-")
            saved = dict(
                record,
                pass_no="{}{}{}-{:03d}".format(day, month, year[2:], number),
                inside=True,
                has_photo=bool(photo),
                booking_id=bookings[0].id if bookings else "",
                changed_at=utc_now(),
            )
            tx.set(ref, saved)
            tx.set(counter, {"passes": number})
            if photo:
                tx.set(self.photos.document(record["id"]), {
                    "image": photo[0], "mime_type": photo[1], "date": record["date"],
                })
            for booking in bookings:
                tx.update(booking.reference, {
                    "status": "Arrived", "updated_at": record["created_at"],
                    "changed_at": utc_now(),
                })
            return saved

        return self._save(run)

    def check_out(self, visitor_id, check, exit_dt):
        """Marks the visitor as out. `check(visitor)` may raise ExitRefused.
        Returns None if the visitor isn't inside."""
        ref = self.visitors.document(visitor_id)

        @firestore.transactional
        def run(tx):
            visitor = ref.get(transaction=tx).to_dict()
            if not visitor or not visitor.get("inside"):
                return None
            check(visitor)
            tx.update(ref, {
                "inside": False,
                "out_time": exit_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "out_date": exit_dt.date().isoformat(),
                "changed_at": utc_now(),
            })
            return visitor

        return self._save(run)

    def get_photo(self, visitor_id):
        return self.photos.document(visitor_id).get(timeout=TIMEOUT).to_dict()

    # --- Bookings ---

    def add_booking(self, record):
        same_mobile = _where(self.bookings, "visitor_mobile", "==", record["visitor_mobile"])

        @firestore.transactional
        def run(tx):
            for other in _where(same_mobile, "status", "==", "Pending").stream(transaction=tx):
                if other.get("visit_date") == record["visit_date"]:
                    raise DuplicateBooking()
            tx.set(self.bookings.document(record["id"]), dict(record, changed_at=utc_now()))

        self._save(run)

    def get_booking(self, booking_id):
        return self.bookings.document(booking_id).get(timeout=TIMEOUT).to_dict()

    def cancel_booking(self, booking_id, now):
        ref = self.bookings.document(booking_id)

        @firestore.transactional
        def run(tx):
            booking = ref.get(transaction=tx).to_dict()
            if not booking or booking.get("status") != "Pending" or booking_is_over(booking, now):
                return False
            tx.update(ref, {
                "status": "Cancelled", "updated_at": now.isoformat(), "changed_at": utc_now(),
            })
            return True

        return self._save(run)

    def pending_bookings(self, now, mobile=None):
        """Bookings still open. Closes the ones whose time has passed."""
        query = _where(self.bookings, "status", "==", "Pending")
        if mobile:
            query = _where(query, "visitor_mobile", "==", mobile)
        still_open = []
        for snapshot in query.stream(timeout=TIMEOUT):
            booking = snapshot.to_dict()
            if not booking_is_over(booking, now):
                still_open.append(booking)
                continue
            try:
                snapshot.reference.update(
                    {"status": "Closed", "updated_at": now.isoformat(), "changed_at": utc_now()},
                    # Skip it if the gate changed it a moment ago.
                    option=self.db.write_option(last_update_time=snapshot.update_time),
                )
            except (google_exceptions.FailedPrecondition, google_exceptions.Aborted):
                pass
        still_open.sort(key=lambda b: (b.get("visit_date", ""), b.get("created_at", "")))
        return still_open

    def bookings_by(self, email):
        return _rows(_where(self.bookings, "booked_by_email", "==", email))

    def recent_bookings(self, limit=100):
        return _rows(
            self.bookings.order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit)
        )


def new_id():
    return uuid.uuid4().hex


_store = None
_store_lock = threading.Lock()


def get_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = GatePassStore(
                firestore.client(firebase_app(), os.getenv("FIRESTORE_DATABASE_ID") or None)
            )
        return _store
