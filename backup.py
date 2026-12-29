"""The nightly backup.

A small program on the college's server PC (backup-program/) reads everything
through /api/backup with a key the admin creates, saves it as an Excel file, a
JSON file and the visitors' photos, then reports here that it was saved.

    GET                             the list of sheets and the server's time
    GET ?sheet=NAME&since=&after=   one page of a sheet
    GET ?photo=VISITOR_ID           one photo
    POST {"action": "saved"}        or "failed"
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, jsonify, request, session
from google.cloud.firestore_v1.base_query import FieldFilter
from pytz import timezone as named_zone

from store import get_store, utc_now

bp = Blueprint("backup", __name__)
IST = named_zone("Asia/Kolkata")
PAGE_SIZE = 200
TIMEOUT = 25
KEY_PATTERN = re.compile(r"gbk_[\w-]{43}", re.ASCII)
# One night plus two hours.
LATE_AFTER = timedelta(hours=26)
PROGRAM_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup-program")


# --- What is saved ---

def _clean(value):
    # Control characters aren't allowed in an Excel file.
    return re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value or ""))


def _india_time(value):
    """'2026-12-29 17:00' in Indian time, which sorts correctly in Excel."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value or "")
    if moment.tzinfo:
        moment = moment.astimezone(IST)
    return moment.strftime("%Y-%m-%d %H:%M")


def photo_file(visitor):
    """Where the program saves this visitor's photo. The name holds the
    visitor's id, so that a photo can be matched to its record again."""
    if not visitor.get("has_photo"):
        return ""
    number = re.sub(r"[^\w-]", "", str(visitor.get("pass_no") or ""), flags=re.ASCII)
    month = str(visitor.get("date") or "")[:7]
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        month = "0000-00"
    return f"Photos\\{month}\\{number}_{visitor['id']}.jpg"


def _visitor(v):
    out = str(v.get("out_time") or "")
    return [
        v.get("pass_no"), v.get("date"), str(v.get("in_time") or "")[:8], v.get("out_date"),
        # Checkouts store the date as well; older rows hold only a time.
        out.split(" ")[-1], "Yes" if v.get("inside") else "No", v.get("name"), v.get("mobile"),
        v.get("designation"), v.get("company"), v.get("purpose"), v.get("to_meet"),
        v.get("department"), v.get("vehicle_number"), v.get("laptop"), v.get("entered_by"),
        photo_file(v),
    ]


def _booking(b):
    return [
        b.get("visit_date"), b.get("status"), b.get("visitor_name"), b.get("visitor_mobile"),
        b.get("purpose"), b.get("company"), b.get("vehicle_number"), b.get("host_name"),
        b.get("host_department"), b.get("booked_by_email"), _india_time(b.get("created_at")),
        _india_time(b.get("updated_at")),
    ]


def _staff(s):
    return [s.get("name"), s.get("email"), s.get("role"), s.get("department"),
            "Yes" if s.get("student_allowed") else "", _india_time(s.get("updated_at"))]


# `keep_old`: only grows, so each night asks for what changed since the last one.
SHEETS = {
    "visitors": {
        "title": "Visitors", "keep_old": True, "cells": _visitor,
        "columns": [
            "Pass Number", "Date In", "Time In", "Date Out", "Time Out", "Still Inside", "Name",
            "Mobile", "Category", "Company", "Purpose", "To Meet", "Department", "Vehicle",
            "Laptop", "Entered By", "Photo File",
        ],
    },
    "bookings": {
        "title": "Bookings", "keep_old": True, "cells": _booking,
        "columns": [
            "Visit Date", "Status", "Visitor", "Mobile", "Purpose", "Company", "Vehicle", "Host",
            "Department", "Booked By", "Booked On", "Last Change",
        ],
    },
    "staff": {
        "title": "Staff", "keep_old": False, "cells": _staff,
        "columns": ["Name", "Email", "Role", "Department", "Student Email Allowed", "Last Change"],
    },
}


def read_page(name, since, after):
    sheet = SHEETS[name]
    collection = get_store().db.collection(name)
    if since and sheet["keep_old"]:
        query = collection.where(filter=FieldFilter("changed_at", ">=", since))
        query = query.order_by("changed_at").order_by("__name__")
        if after:
            changed_at, _, last_id = after.partition("|")
            query = query.start_after({"changed_at": changed_at, "__name__": last_id})
    else:
        # The first backup goes by id, so records saved before `changed_at`
        # existed are included.
        query = collection.order_by("__name__")
        if after:
            query = query.start_after({"__name__": after})
    rows, last = [], None
    for last in query.limit(PAGE_SIZE).stream(timeout=TIMEOUT):
        record = dict({"id": last.id}, **last.to_dict())
        record["id"] = last.id
        rows.append({
            "id": last.id,
            "cells": [_clean(cell) for cell in sheet["cells"](record)],
            # The whole record on one line, for putting it back into a database.
            "raw": json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str),
        })
    following = None
    if len(rows) == PAGE_SIZE:
        by_change = since and sheet["keep_old"]
        following = f"{last.get('changed_at')}|{last.id}" if by_change else last.id
    return {"rows": rows, "next": following}


# --- The key and the last result ---

def _state_ref():
    return get_store().db.collection("backup").document("state")


def get_state():
    return _state_ref().get(timeout=TIMEOUT).to_dict() or {}


def _moment(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def describe_state(now=None):
    """What the admin sees about the backup."""
    state = get_state()
    created, saved = _moment(state.get("key_created_at")), _moment(state.get("last_success_at"))
    now = now or datetime.now(timezone.utc)
    return {
        "ready": bool(created),
        # A new key gets a day to be set up on the PC.
        "late": bool(created) and now - max(filter(None, (created, saved))) > LATE_AFTER,
        "key_ending": state.get("key_ending", ""),
        "key_created": _nice_time(created),
        "last": _nice_time(saved),
        "file": state.get("file", ""),
        "visitors": state.get("visitors"),
        "photos": state.get("photos"),
        "computer": state.get("computer", ""),
        "warning": state.get("warning", ""),
        "error": state.get("last_error", ""),
        "error_at": _nice_time(_moment(state.get("last_error_at"))),
    }


def _nice_time(moment):
    return moment.astimezone(IST).strftime("%d-%m-%Y, %I:%M %p") if moment else ""


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _has_key():
    header = request.headers.get("Authorization", "")
    key = header[len("Bearer "):] if header.startswith("Bearer ") else ""
    # Refused without a database read, so strangers can't use those up.
    if not KEY_PATTERN.fullmatch(key):
        return False
    return hmac.compare_digest(_hash(key), get_state().get("key_hash") or "")


def _refuse(message, status):
    return jsonify({"status": "error", "message": message}), status


# --- Used by the program ---

@bp.route("/api/backup", methods=["GET"])
def read():
    if not _has_key():
        return _refuse("The backup key is wrong or was replaced.", 401)
    photo = request.args.get("photo")
    if photo:
        found = None if "/" in photo else get_store().get_photo(photo)
        if not found:
            return _refuse("There is no such photo.", 404)
        return Response(found["image"], mimetype=found.get("mime_type") or "image/jpeg")
    name = request.args.get("sheet")
    if not name:
        return jsonify({"now": utc_now(), "sheets": [
            {"name": key, "title": sheet["title"], "keepOld": sheet["keep_old"],
             "columns": sheet["columns"]}
            for key, sheet in SHEETS.items()
        ]})
    since = request.args.get("since", "")
    if name not in SHEETS or (since and not re.fullmatch(r"[\d:.TZ-]{20,30}", since)):
        return _refuse("Unknown request.", 400)
    return jsonify(read_page(name, since, request.args.get("after", "")))


@bp.route("/api/backup", methods=["POST"])
def report():
    if not _has_key():
        return _refuse("The backup key is wrong or was replaced.", 401)
    data = request.get_json(silent=True) or {}
    if data.get("action") == "failed":
        _state_ref().set({
            "last_error": str(data.get("error") or "Unknown error")[:500],
            "last_error_at": utc_now(),
        }, merge=True, timeout=TIMEOUT)
        return jsonify({"ok": True})
    counts = [data.get("visitors"), data.get("photos")]
    if data.get("action") != "saved" or any(type(n) is not int or n < 0 for n in counts):
        return _refuse("Unknown request.", 400)
    before = get_state().get("visitors") or 0
    warnings = [str(data.get("warning") or "")[:500]]
    if counts[0] < before:
        # Visits are never taken out of the file, so the PC must have lost its copy.
        warnings.insert(0, f"The file holds {counts[0]} visits, but the one before held {before}. "
                           "Keep the older files.")
    _state_ref().set({
        "last_success_at": utc_now(),
        "file": str(data.get("file") or "")[:200],
        "visitors": counts[0],
        "photos": counts[1],
        "computer": str(data.get("computer") or "")[:100],
        "warning": " ".join(filter(None, warnings)),
        "last_error": "",
        "last_error_at": "",
    }, merge=True, timeout=TIMEOUT)
    return jsonify({"ok": True})


# --- Used by the admin ---

@bp.route("/api/admin/backup/key", methods=["POST"])
def new_key():
    """Makes a new key, which stops the old one. It is shown only this once."""
    if session.get("role") != "Admin":
        return _refuse("Unauthorized", 403)
    key = "gbk_" + secrets.token_urlsafe(32)
    _state_ref().set({
        # Only a fingerprint is kept, so the key can't be read back.
        "key_hash": _hash(key),
        "key_ending": key[-4:],
        "key_created_at": utc_now(),
        "key_created_by": session["user"],
    }, merge=True, timeout=TIMEOUT)
    return jsonify({"status": "success", "key": key})


@bp.route("/api/backup/setup", methods=["GET"])
def setup_file():
    """The one file the admin runs on the server PC, with this site's address."""
    if session.get("role") != "Admin":
        return _refuse("Not found", 404)

    def part(name):
        with open(os.path.join(PROGRAM_FOLDER, name), encoding="utf-8") as file:
            return file.read()

    local = request.host.split(":")[0] in ("localhost", "127.0.0.1")
    site = f"{'http' if local else 'https'}://{request.host}"
    content = "\n".join([
        part("start.cmd"), "#---SETUP---", part("setup.ps1").replace("__SITE__", site),
        "#---PROGRAM---", part("backup.ps1"),
    ])
    return Response(content.replace("\n", "\r\n").encode("ascii"), headers={
        "Content-Type": "application/octet-stream",
        "Content-Disposition": 'attachment; filename="GatePass-Backup-Setup.cmd"',
    })
