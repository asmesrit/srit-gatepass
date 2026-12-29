import os
import base64
import binascii
import csv
import logging
import re
import time as clock
from datetime import date, datetime, time, timedelta
from dotenv import load_dotenv
from io import StringIO
from firebase_admin import auth as firebase_auth
from firebase_admin import exceptions as firebase_exceptions
from flask import Flask, Response, jsonify, redirect, render_template, request, session
from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from pytz import timezone
from requests.exceptions import RequestException

import backup
from store import (
    CLOSING_TIME,
    AlreadyInside,
    DuplicateBooking,
    ExitRefused,
    FirebaseConfigurationError,
    LastAdmin,
    booking_is_over,
    firebase_app,
    get_store,
    new_id,
    using_emulator,
)

# Load env vars before anything else
if os.getenv("PYTHON_DOTENV_DISABLED") != "1":
    load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)

app.register_blueprint(backup.bp)

app.secret_key = os.getenv("FLASK_SECRET_KEY")
if not app.secret_key:
    raise RuntimeError("FLASK_SECRET_KEY must be configured.")

_is_prod = (
    os.getenv("APP_ENV", "").lower() == "production"
    or os.getenv("VERCEL", "") == "1"
)
try:
    _session_hours = max(1, int(os.getenv("SESSION_HOURS", "8")))
except ValueError:
    _session_hours = 8

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    SESSION_COOKIE_SECURE=os.getenv(
        "COOKIE_SECURE",
        "true" if _is_prod else "false",
    ).lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=_session_hours),
)

# Address of the SRIT Apps portal, the page that lists every campus app.
PORTAL_URL = os.getenv("PORTAL_URL") or "https://apps.asmesrit.com"
app.jinja_env.globals["portal_url"] = PORTAL_URL

logger = logging.getLogger(__name__)
IST = timezone("Asia/Kolkata")

ROLES = ("Admin", "Principal", "Faculty", "Security")
# The principal sees every visit, like the admin, but changes nothing.
VIEWERS = ("Admin", "Principal")
BOOKERS = ("Admin", "Principal", "Faculty")
# Errors that mean Firebase could not be reached or is not set up.
CLOUD_ERRORS = (
    FirebaseConfigurationError,
    firebase_exceptions.FirebaseError,
    GoogleAPIError,
    GoogleAuthError,
    RequestException,
)
BOOK_AHEAD_DAYS = 90
MAX_TEXT = 120
PURPOSES = ("Official Visit", "Meeting", "Inspection", "Guest Lecture", "Personal", "Others")
CATEGORIES = ("Visitor", "Parent", "Student", "Vendor", "Guest")
app.jinja_env.globals.update(purposes=PURPOSES, categories=CATEGORIES)

# How long a change to someone's access takes to reach people already signed in.
STAFF_CACHE_SECONDS = 60
_staff_cache = {}


# Department Code to Full Name Mapping
DEPT_MAPPING = {
    'cse': 'CSE',
    'it': 'IT',
    'ece': 'ECE',
    'eee': 'EEE',
    'mech': 'MECH',
    'aids': 'AIDS',
    'sh': 'Science and Humanities',

}


def normalize_role(role_value):
    role_text = str(role_value or '').strip().title()
    return role_text if role_text in ROLES else ''


def get_dept_from_email(email):
    local_part = str(email or "").split("@", 1)[0]
    dept_code = local_part.split(".")[-1].lower()
    return DEPT_MAPPING.get(dept_code, "STAFF")


# How the college's mail admin names student accounts:
#   arun.9900123@   name and roll number (or its last six digits)
#   9900123.arun@   roll number first
#   arun.lecse@     name, "le" and the department
# Staff are name.department@, such as kumar.it@.
COLLEGE_DOMAIN = "sritcbe.ac.in"
STUDENT_DEPARTMENTS = (
    "cse|it|ece|eee|mech|mec|me|aids|ads|aiml|csbs|csd|cs|civil|ce|bme|mba|mca|sh"
)
STUDENT_MESSAGE = "This is a student email. Students can't use Gate Pass."


def is_student_email(email):
    local_part, _, domain = str(email or "").strip().lower().partition("@")
    if domain != COLLEGE_DOMAIN:
        return False
    parts = local_part.split(".")
    return any(sum(c.isdigit() for c in part) >= 5 for part in parts) or (
        len(parts) > 1 and re.fullmatch(f"le({STUDENT_DEPARTMENTS})", parts[-1]) is not None
    )


def blocked_student(email, record):
    """A student email, unless the admin approved that person on the Staff page."""
    return is_student_email(email) and (record or {}).get("student_allowed") is not True


def parse_datetime(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        for pattern in ("%Y-%m-%d", "%d-%m-%Y"):
            try:
                return datetime.strptime(text, pattern)
            except ValueError:
                continue
    return None


def datetime_sort_key(value):
    parsed = parse_datetime(value)
    if parsed is None:
        return 0
    if parsed.tzinfo is None:
        parsed = IST.localize(parsed)
    return parsed.timestamp()


def format_time(time_value):
    if time_value is None:
        return ''
    if isinstance(time_value, datetime):
        return time_value.strftime("%I:%M %p")
    if isinstance(time_value, time):
        return time_value.strftime("%I:%M %p")
    text = str(time_value).strip()
    parsed = parse_datetime(text)
    if parsed:
        return parsed.strftime("%I:%M %p")
    for pattern in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, pattern).strftime("%I:%M %p")
        except ValueError:
            continue
    return text


def format_date(value):
    parsed = parse_datetime(value)
    return parsed.strftime("%d-%m-%Y") if parsed else str(value or "")


def format_exit(row):
    """Exit time for display, with the date added when it isn't the entry day.

    Checkouts store "YYYY-MM-DD HH:MM:SS" in out_time. Older rows hold only a
    time, so their exit date is unknown and just the time is shown.
    """
    text = format_time(row.get("out_time"))
    exit_dt = parse_datetime(row.get("out_time"))
    entry_dt = parse_datetime(row.get("date"))
    if exit_dt and entry_dt and exit_dt.date() != entry_dt.date():
        return "{}, {}".format(text, exit_dt.strftime("%d-%m-%Y"))
    return text


def decode_photo_data_url(value):
    if not isinstance(value, str) or "," not in value:
        raise ValueError("A captured visitor photo is required.")
    header, encoded = value.split(",", 1)
    mime_types = {
        "data:image/jpeg;base64": ("image/jpeg", b"\xff\xd8\xff"),
        "data:image/png;base64": ("image/png", b"\x89PNG\r\n\x1a\n"),
    }
    if header not in mime_types:
        raise ValueError("Only JPEG or PNG visitor photos are accepted.")
    if len(encoded) > 1000 * 1024:
        raise ValueError("The visitor photo is too large. Take it again.")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("Visitor photo data is invalid.") from error
    mime_type, signature = mime_types[header]
    if not image_bytes.startswith(signature):
        raise ValueError("Visitor photo data does not match its image type.")
    if len(image_bytes) > 700 * 1024:
        raise ValueError("The visitor photo is too large. Take it again.")
    return image_bytes, mime_type


def _firebase_admin_auth():
    firebase_app()
    return firebase_auth


def text(data, key, default=""):
    """One field from a form, trimmed and kept to a sensible length."""
    return str(data.get(key) or "").strip()[:MAX_TEXT] or default


def clean_mobile(value):
    """The 10-digit mobile number, or '' if it isn't one."""
    digits = re.sub(r"[\s-]", "", str(value or ""))
    digits = re.sub(r"^(\+91|91(?=\d{10}$)|0(?=\d{10}$))", "", digits)
    return digits if re.fullmatch(r"[0-9]{10}", digits) else ""


def fail(message, status=400, **extra):
    return jsonify({"status": "error", "message": message, **extra}), status


def first_visit_date(now):
    """Today, or tomorrow once today's bookings have closed."""
    closed = now.time() >= CLOSING_TIME
    return now.date() + timedelta(days=1 if closed else 0)


# --- WHO IS SIGNED IN ---

def staff_member(email, fresh=False):
    cached = _staff_cache.get(email)
    if cached and not fresh and clock.monotonic() - cached[0] < STAFF_CACHE_SECONDS:
        return cached[1]
    record = get_store().get_staff(email)
    _staff_cache[email] = (clock.monotonic(), record)
    return record


def _put_in_session(record, email):
    session["user"] = email
    session["role"] = normalize_role(record.get("role"))
    session["name"] = str(record.get("name") or "").strip() or email
    session["dept"] = str(record.get("department") or "").strip() or get_dept_from_email(email)


@app.before_request
def refresh_access():
    """Removing someone, or changing their role, reaches them within a minute."""
    if request.endpoint in ("static", "logout", "api_health", "api_login", "index"):
        return None
    email = session.get("user")
    if not email:
        return None
    record = staff_member(email)
    if not record or not normalize_role(record.get("role")) or blocked_student(email, record):
        session.clear()
        if request.path.startswith("/api/"):
            return fail("Your access to Gate Pass has ended.", 401)
        return redirect("/")
    if (record.get("role"), record.get("name"), record.get("department")) != (
        session.get("role"), session.get("name"), session.get("dept")
    ):
        _put_in_session(record, email)
    return None


def allowed(*roles):
    return session.get("role") in roles


@app.after_request
def protect(response):
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.endpoint != "static":
        response.headers.setdefault("Cache-Control", "private, no-store")
    return response


def handle_cloud_error(error):
    logger.error("Firebase request failed: %s", error,
                 exc_info=(type(error), error, error.__traceback__))
    message = "The app can't reach its database right now. Please try again."
    if request.path.startswith("/api/"):
        return fail(message, 503)
    return message, 503


for _error in CLOUD_ERRORS:
    app.register_error_handler(_error, handle_cloud_error)

# --- ROUTES ---

@app.route('/')
def index():
    firebase_config_variables = {
        "apiKey": "FIREBASE_API_KEY",
        "authDomain": "FIREBASE_AUTH_DOMAIN",
        "projectId": "FIREBASE_PROJECT_ID",
        "appId": "FIREBASE_APP_ID",
    }
    firebase_config = {
        config_key: os.getenv(environment_key, "").strip()
        for config_key, environment_key in firebase_config_variables.items()
    }
    missing_firebase_config = [
        environment_key
        for config_key, environment_key in firebase_config_variables.items()
        if not firebase_config[config_key]
    ]
    return render_template(
        "login.html",
        firebase_config=firebase_config,
        firebase_configured=not missing_firebase_config,
        missing_firebase_config=missing_firebase_config,
        auth_emulator=os.getenv("FIREBASE_AUTH_EMULATOR_HOST", "") if using_emulator() else "",
    )


@app.route('/api/health', methods=['GET'])
def api_health():
    """Whether sign-in and the database are ready. Shows nothing private."""
    checks = {
        "firebase_web": all(os.getenv(key, "").strip() for key in (
            "FIREBASE_API_KEY", "FIREBASE_AUTH_DOMAIN", "FIREBASE_PROJECT_ID", "FIREBASE_APP_ID",
        )),
        "database": False,
    }
    errors = {}
    try:
        get_store().count_inside()
        checks["database"] = True
    except (*CLOUD_ERRORS, ValueError, OSError) as error:
        logger.exception("Health check: the database could not be read")
        errors["database"] = type(error).__name__
    ready = all(checks.values())
    return jsonify({
        "status": "ok" if ready else "degraded", "checks": checks, "errors": errors,
    }), (200 if ready else 503)


@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json(silent=True) or {}
    id_token = str(data.get("idToken") or "").strip()
    if not id_token:
        return fail("Google sign-in token is required.")
    try:
        auth = _firebase_admin_auth()
    except (*CLOUD_ERRORS, ValueError, OSError):
        logger.exception("Firebase is not configured")
        return fail("Sign-in is temporarily unavailable.", 503)
    try:
        decoded_token = auth.verify_id_token(id_token, check_revoked=True)
    except (ValueError, firebase_exceptions.FirebaseError):
        logger.exception("Firebase ID token verification failed")
        return fail("Google sign-in could not be verified.", 401)

    email = str(decoded_token.get("email") or "").strip().lower()
    if decoded_token.get("email_verified") is not True:
        return fail("Verify your Google email before signing in.", 403)
    record = staff_member(email, fresh=True)
    if blocked_student(email, record):
        return fail(STUDENT_MESSAGE, 403)
    if not record or not normalize_role(record.get("role")):
        return fail("Your email isn't on the Gate Pass staff list. Ask the admin to add you.", 403)

    session.clear()
    session.permanent = True
    _put_in_session(record, email)
    return jsonify({"status": "success", "redirect": "/dashboard"})


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


# --- VISITS ---

def _combine_visitor_entry_dt(row):
    parsed_date = parse_datetime(row.get("date"))
    parsed_created = parse_datetime(row.get("created_at"))
    if parsed_created is not None:
        if parsed_created.tzinfo is None:
            return IST.localize(parsed_created)
        return parsed_created.astimezone(IST)
    if parsed_date is not None:
        in_time_text = str(row.get("in_time") or "").strip()
        for pattern in ("%H:%M:%S", "%H:%M"):
            try:
                parsed_time = datetime.strptime(in_time_text, pattern).time()
                return IST.localize(datetime.combine(parsed_date.date(), parsed_time))
            except ValueError:
                continue
        return IST.localize(datetime.combine(parsed_date.date(), time.min))
    return None


def _format_duration_inside(row, now_ist):
    entry_dt = _combine_visitor_entry_dt(row)
    if entry_dt is None:
        return ""
    total_minutes = max(0, int((now_ist - entry_dt).total_seconds() // 60))
    days, rem_minutes = divmod(total_minutes, 1440)
    hours, minutes = divmod(rem_minutes, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _compute_analytics_bucket(rows):
    dept_counts = {}
    category_counts = {}
    hour_counts = {}
    host_counts = {}
    inside = 0
    vehicles = 0
    laptops = 0

    for row in rows:
        if row.get("inside"):
            inside += 1
        vehicle = str(row.get("vehicle_number") or "").strip()
        if vehicle and vehicle != "-":
            vehicles += 1
        laptop = str(row.get("laptop") or "").strip()
        if laptop and laptop != "-":
            laptops += 1

        dept = str(row.get("department") or "").strip() or "Unspecified"
        dept_counts[dept] = dept_counts.get(dept, 0) + 1

        category = str(row.get("designation") or "").strip() or "Visitor"
        category_counts[category] = category_counts.get(category, 0) + 1

        host = str(row.get("to_meet") or "").strip()
        if host:
            host_counts[host] = host_counts.get(host, 0) + 1

        entry_dt = _combine_visitor_entry_dt(row)
        if entry_dt is not None:
            hour_counts[entry_dt.hour] = hour_counts.get(entry_dt.hour, 0) + 1

    return {
        "total": len(rows),
        "inside": inside,
        "vehicles": vehicles,
        "laptops": laptops,
        "by_department": sorted(dept_counts.items(), key=lambda x: (-x[1], x[0])),
        "by_category": sorted(category_counts.items(), key=lambda x: (-x[1], x[0])),
        "by_hour": [
            (f"{hour:02d}:00", count)
            for hour, count in sorted(hour_counts.items())
        ],
        "top_hosts": sorted(host_counts.items(), key=lambda x: (-x[1], x[0]))[:5],
    }


def newest_first(rows, field="created_at"):
    return sorted(rows, key=lambda row: datetime_sort_key(row.get(field)), reverse=True)


def pass_number(row):
    return row.get("pass_no") or str(row.get("id") or "")[:8]


def photo_url(row):
    return "/api/photo/{}".format(row.get("id")) if row.get("has_photo") else ""


def visit_view(row, now):
    """One visit as the screens show it."""
    entered = parse_datetime(row.get("date"))
    return {
        "id": row.get("id", ""),
        "pass_no": pass_number(row),
        "date": format_date(row.get("date")),
        "in_time": format_time(row.get("in_time")),
        "mobile": row.get("mobile", ""),
        "name": row.get("name", ""),
        "designation": row.get("designation") or "Visitor",
        "company": row.get("company", ""),
        "purpose": row.get("purpose") or "",
        "laptop": row.get("laptop") or "-",
        "vehicle_number": row.get("vehicle_number") or "-",
        "to_meet": row.get("to_meet", ""),
        "department": row.get("department", ""),
        "out_time": format_exit(row),
        "entered_by": row.get("entered_by", ""),
        "duration": _format_duration_inside(row, now) if row.get("inside") else "",
        "is_previous_day": bool(
            row.get("inside") and entered and entered.date() < now.date()
        ),
        "photo_url": photo_url(row),
    }


def booking_view(row, now):
    """One booking as the screens show it."""
    booked = parse_datetime(row.get("booking_time"))
    status = str(row.get("status") or "Pending")
    if status == "Pending" and booking_is_over(row, now):
        status = "Closed"
    return {
        "id": row.get("id", ""),
        "visit_date": format_date(row.get("visit_date")),
        "is_today": row.get("visit_date") == now.date().isoformat(),
        "booked_on": booked.strftime("%d-%m-%Y %I:%M %p") if booked else "",
        "visitor_name": row.get("visitor_name", ""),
        "visitor_mobile": row.get("visitor_mobile", ""),
        "company": row.get("company") or "-",
        "vehicle_number": row.get("vehicle_number") or "-",
        "purpose": row.get("purpose", ""),
        "host_name": row.get("host_name", ""),
        "host_department": row.get("host_department", ""),
        "booked_by_email": row.get("booked_by_email", ""),
        "status": status,
    }


@app.route('/dashboard')
def dashboard():
    if 'user' not in session:
        return redirect('/')
    now = datetime.now(IST)
    first_date = first_visit_date(now)
    dates = {
        "first_date": first_date.isoformat(),
        "last_date": (now.date() + timedelta(days=BOOK_AHEAD_DAYS)).isoformat(),
        "closing_time": CLOSING_TIME.strftime("%I:%M %p").lstrip("0"),
    }
    role = session['role']
    if role == 'Security':
        return render_template('security_dashboard.html')
    if role == 'Faculty':
        return render_template('faculty_dashboard.html', **dates)

    store = get_store()
    today = now.date()
    week = store.visitors_between((today - timedelta(days=6)).isoformat(), today.isoformat())
    today_rows = [row for row in week if row.get("date") == today.isoformat()]
    inside = [visit_view(row, now) for row in newest_first(store.visitors_inside())]
    recent = [visit_view(row, now) for row in store.recent_visitors(50)]
    pending = [booking_view(row, now) for row in store.pending_bookings(now)]
    past = [booking_view(row, now) for row in store.recent_bookings(100)]
    past = [row for row in past if row["status"] != "Pending"][:50]

    staff = []
    if role == 'Admin':
        for row in store.list_staff():
            email = row.get("email", "")
            staff.append({
                "email": email,
                "name": row.get("name") or "-",
                "role": normalize_role(row.get("role")) or "-",
                "department": row.get("department") or get_dept_from_email(email),
                "student": is_student_email(email),
                "student_allowed": row.get("student_allowed") is True,
            })
        staff.sort(key=lambda u: (u["role"], u["name"].lower(), u["email"]))

    departments = set(DEPT_MAPPING.values())
    departments.update(row["department"] for row in inside + recent + staff if row["department"])
    return render_template(
        'admin_dashboard.html',
        is_admin=role == 'Admin',
        visitors=recent,
        active_visitors=inside,
        bookings=pending,
        past_bookings=past,
        admin_stats={
            "active_count": len(inside),
            "today_entries": len(today_rows),
            "today_checkouts": store.count_exits(today.isoformat()),
            "pending_bookings": len(pending),
            "previous_day_open": sum(row["is_previous_day"] for row in inside),
            "total_visits": store.count_visitors(),
        },
        analytics={
            "today": _compute_analytics_bucket(today_rows),
            "week": _compute_analytics_bucket(week),
        },
        access_users=staff,
        backup=backup.describe_state() if role == 'Admin' else None,
        roles=ROLES,
        department_options=sorted(departments),
        designation_options=sorted(set(CATEGORIES) | {row["designation"] for row in recent}),
        **dates,
    )


@app.route('/api/analytics/month', methods=['GET'])
def month_analytics():
    if not allowed(*VIEWERS):
        return fail("Unauthorized", 403)
    today = datetime.now(IST).date()
    rows = get_store().visitors_between(
        (today - timedelta(days=29)).isoformat(), today.isoformat()
    )
    return jsonify({"status": "success", "data": _compute_analytics_bucket(rows)})


# --- STAFF ---

@app.route('/api/admin/staff', methods=['POST'])
def save_staff():
    """Adds someone, or changes the person already using that email."""
    if not allowed('Admin'):
        return fail("Unauthorized", 403)
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    name = text(data, "name")
    role = normalize_role(data.get("role"))
    if len(email) > MAX_TEXT or not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+", email):
        return fail("Enter a valid email address.")
    student_allowed = is_student_email(email) and data.get("student_allowed") is True
    if is_student_email(email) and not student_allowed:
        return fail("This is a student email. To let this person in, tick Allow this student email.")
    if not name:
        return fail("Enter the person's name.")
    if not role:
        return fail("Choose a role.")
    if email == session["user"] and role != "Admin":
        return fail("You can't take away your own admin role.")
    try:
        before = get_store().save_staff({
            "email": email,
            "name": name,
            "role": role,
            "department": text(data, "department") or get_dept_from_email(email),
            "student_allowed": student_allowed,
            "updated_by": session["user"],
            "updated_at": datetime.now(IST).isoformat(),
        })
    except LastAdmin:
        return fail("The app needs at least one admin.")
    _staff_cache.pop(email, None)
    return jsonify({"status": "success", "added": before is None})


@app.route('/api/admin/staff/remove', methods=['POST'])
def remove_staff():
    if not allowed('Admin'):
        return fail("Unauthorized", 403)
    email = str((request.get_json(silent=True) or {}).get("email") or "").strip().lower()
    if not email or "/" in email:
        return fail("Choose a person to remove.")
    if email == session["user"]:
        return fail("You can't remove yourself.")
    try:
        removed = get_store().remove_staff(email)
    except LastAdmin:
        return fail("The app needs at least one admin.")
    _staff_cache.pop(email, None)
    if not removed:
        return fail("That person is no longer on the list.", 404)
    return jsonify({"status": "success"})


# --- BOOKINGS ---

@app.route('/api/book_visitor', methods=['POST'])
def book_visitor():
    if not allowed(*BOOKERS):
        return fail("Unauthorized", 403)
    data = request.get_json(silent=True) or {}
    mobile = clean_mobile(data.get('mobile'))
    visitor_name = text(data, 'name')
    purpose = text(data, 'purpose')
    if not visitor_name or not purpose:
        return fail("Name, mobile, and purpose are required.")
    if not mobile:
        return fail("Enter a 10-digit mobile number.")

    now = datetime.now(IST)
    first = first_visit_date(now)
    try:
        visit_date = date.fromisoformat(str(data.get("visit_date") or ""))
    except ValueError:
        return fail("Choose the visit date.")
    if visit_date < now.date():
        return fail("The visit date has already passed.")
    if visit_date < first:
        return fail("Bookings for today closed at {}. Choose a later date.".format(
            CLOSING_TIME.strftime("%I:%M %p").lstrip("0")))
    if visit_date > now.date() + timedelta(days=BOOK_AHEAD_DAYS):
        return fail("Choose a date within the next {} days.".format(BOOK_AHEAD_DAYS))

    host_name, host_department = session['name'], session['dept']
    if allowed(*VIEWERS):
        host_name = text(data, 'to_meet', host_name)
        host_department = text(data, 'department', session['role'].upper())
    try:
        get_store().add_booking({
            "id": new_id(),
            "booking_time": now.isoformat(),
            "visit_date": visit_date.isoformat(),
            "booked_by_email": session['user'],
            "host_name": host_name,
            "host_department": host_department,
            "visitor_mobile": mobile,
            "visitor_name": visitor_name,
            "purpose": purpose,
            "status": "Pending",
            "company": text(data, "company", "-"),
            "vehicle_number": text(data, "vehicle", "-"),
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        })
    except DuplicateBooking:
        return fail("This visitor already has a booking for that date.", 409)
    return jsonify({'status': 'success'})


@app.route('/api/faculty/bookings', methods=['GET'])
def faculty_bookings():
    if not allowed(*BOOKERS):
        return fail("Unauthorized", 403)
    now = datetime.now(IST)
    bookings = [
        booking_view(row, now) for row in newest_first(get_store().bookings_by(session["user"]))
    ]
    summary = {"pending": 0, "arrived": 0, "cancelled": 0, "closed": 0, "total": len(bookings)}
    for booking in bookings:
        key = booking["status"].lower()
        if key in summary:
            summary[key] += 1
    return jsonify({"status": "success", "bookings": bookings, "summary": summary})


@app.route('/api/bookings/cancel', methods=['POST'])
def cancel_booking():
    if not allowed(*BOOKERS):
        return fail("Unauthorized", 403)
    booking_id = str((request.get_json(silent=True) or {}).get('booking_id') or '').strip()
    if not booking_id or "/" in booking_id:
        return fail("Booking ID is required.")
    store = get_store()
    booking = store.get_booking(booking_id)
    if not booking:
        return fail("Booking not found.", 404)
    # Only the admin may cancel someone else's booking.
    if not allowed('Admin') and booking.get("booked_by_email") != session["user"]:
        return fail("Unauthorized", 403)
    if not store.cancel_booking(booking_id, datetime.now(IST)):
        return fail("Only pending bookings can be cancelled.")
    return jsonify({'status': 'success'})


# --- THE GATE ---

@app.route('/api/security/stats', methods=['GET'])
def security_stats():
    if not allowed('Security'):
        return fail("Unauthorized", 403)
    store = get_store()
    return jsonify({
        "status": "success",
        "active_visitors": store.count_inside(),
        "today_entries": store.count_entries(datetime.now(IST).date().isoformat()),
    })


@app.route('/api/get_today_bookings', methods=['GET'])
def get_today_bookings():
    """Open bookings: today's first, then the coming days."""
    if not allowed('Security'):
        return fail("Unauthorized", 403)
    now = datetime.now(IST)
    return jsonify([booking_view(row, now) for row in get_store().pending_bookings(now)])


def _filter_visitors_by_date(start_date, end_date, department="", designation="", status="", query=""):
    try:
        start = date.fromisoformat(str(start_date or "").strip())
        end = date.fromisoformat(str(end_date or "").strip())
    except ValueError as error:
        raise ValueError("Select a valid date range.") from error
    if start > end:
        raise ValueError("Select a valid date range.")
    department, designation, status, query = (
        str(value or "").strip().lower() for value in (department, designation, status, query)
    )

    matched = []
    for row in get_store().visitors_between(start.isoformat(), end.isoformat()):
        if department and str(row.get("department") or "").strip().lower() != department:
            continue
        if designation and str(row.get("designation") or "Visitor").strip().lower() != designation:
            continue
        if status == "inside" and not row.get("inside"):
            continue
        if status == "out" and row.get("inside"):
            continue
        if query and query not in " ".join(str(row.get(key) or "") for key in (
            "pass_no", "name", "mobile", "company", "to_meet", "vehicle_number", "purpose",
        )).lower():
            continue
        matched.append(row)
    return newest_first(matched)


def _report_filters(values):
    return {
        "department": values.get('department', ''),
        "designation": values.get('designation', ''),
        "status": values.get('status', ''),
        "query": values.get('q', ''),
    }


@app.route('/api/admin/filter_data', methods=['POST'])
def filter_data():
    if not allowed(*VIEWERS):
        return fail("Unauthorized", 403)
    data = request.get_json(silent=True) or {}
    try:
        rows = _filter_visitors_by_date(data.get('from'), data.get('to'), **_report_filters(data))
    except ValueError as error:
        return fail(str(error))
    now = datetime.now(IST)
    totals = _compute_analytics_bucket(rows)
    return jsonify({
        'status': 'success',
        'data': [visit_view(row, now) for row in rows],
        'summary': {key: totals[key] for key in ('total', 'inside', 'vehicles', 'laptops')},
    })


def csv_cell(value):
    """Stops Excel from running a visitor's text as a formula."""
    value = str(value if value is not None else "")
    return "'" + value if len(value) > 1 and value[0] in "=+-@\t\r" else value


@app.route('/api/admin/download_report', methods=['GET'])
def download_report():
    if not allowed(*VIEWERS):
        return "Unauthorized", 403
    try:
        rows = _filter_visitors_by_date(
            request.args.get('from'), request.args.get('to'), **_report_filters(request.args)
        )
    except ValueError:
        return "Invalid date range", 400
    start, end = (date.fromisoformat(request.args[key].strip()) for key in ('from', 'to'))

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Pass No', 'Date', 'In Time', 'Out Date', 'Out Time', 'Name', 'Mobile',
                     'Category', 'Company', 'Purpose', 'To Meet', 'Department', 'Vehicle',
                     'Laptop', 'Entered By', 'Photo'])
    for row in rows:
        exit_dt = parse_datetime(row.get('out_time'))
        photo = photo_url(row)
        writer.writerow([csv_cell(value) for value in (
            pass_number(row), format_date(row.get('date')), format_time(row.get('in_time')),
            exit_dt.strftime("%d-%m-%Y") if exit_dt else '', format_time(row.get('out_time')),
            row.get('name', ''), row.get('mobile', ''), row.get('designation') or '',
            row.get('company') or '', row.get('purpose') or '', row.get('to_meet', ''),
            row.get('department', ''), row.get('vehicle_number') or '-', row.get('laptop') or '-',
            row.get('entered_by') or '', request.host_url.rstrip("/") + photo if photo else '',
        )])
    return Response(
        # The mark at the start makes Excel read names in Tamil correctly.
        "\ufeff" + output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=Visitor_Report_{start}_to_{end}.csv"},
    )


@app.route('/api/check_visitor', methods=['GET'])
def check_visitor():
    if not allowed(*ROLES):
        return fail("Unauthorized", 403)
    mobile = clean_mobile(request.args.get('mobile'))
    if not mobile:
        return jsonify({'found': False})
    store = get_store()

    if allowed('Security'):
        now = datetime.now(IST)
        today = now.date().isoformat()
        bookings = store.pending_bookings(now, mobile)
        for row in bookings:
            if row.get("visit_date") == today:
                return jsonify({
                    'found': True,
                    'is_booking': True,
                    'name': row.get('visitor_name', ''),
                    'purpose': row.get('purpose', ''),
                    'department': row.get('host_department', ''),
                    'company': row.get('company') or '-',
                    'vehicle': row.get('vehicle_number') or '',
                    'to_meet': row.get('host_name', ''),
                })
        later = format_date(bookings[0].get("visit_date")) if bookings else ""
    else:
        later = ""

    visits = newest_first(store.visitors_by_mobile(mobile))
    if not visits:
        return jsonify({'found': False, 'booked_for': later})
    row = visits[0]
    result = {
        'found': True,
        'is_booking': False,
        'booked_for': later,
        'name': row.get('name', ''),
        'company': row.get('company') or '',
        'vehicle': row.get('vehicle_number') or '',
    }
    # Who the visitor met before is not shown to other staff.
    if allowed('Security'):
        inside = next((visit for visit in visits if visit.get("inside")), None)
        result.update({
            'designation': row.get('designation') or '',
            'laptop': row.get('laptop') or '-',
            'to_meet': row.get('to_meet', ''),
            'department': row.get('department', ''),
            'inside_since': "{} {}".format(
                format_date(inside.get("date")), format_time(inside.get("in_time"))
            ) if inside else '',
        })
    return jsonify(result)


@app.route('/api/entry', methods=['POST'])
def entry():
    if not allowed('Security'):
        return fail("Unauthorized", 403)
    data = request.get_json(silent=True) or {}
    if any(not text(data, field) for field in ("mobile", "name", "to_meet", "department")):
        return fail("Name, mobile, host, and department are required.")
    mobile = clean_mobile(data["mobile"])
    if not mobile:
        return fail("Enter a 10-digit mobile number.")
    photo = None
    if data.get("image"):
        try:
            photo = decode_photo_data_url(data["image"])
        except ValueError as error:
            return fail(str(error))

    now = datetime.now(IST)
    try:
        saved = get_store().add_visitor({
            "id": new_id(),
            "date": now.date().isoformat(),
            "in_time": now.time().replace(microsecond=0).isoformat(),
            "mobile": mobile,
            "name": text(data, "name"),
            "designation": text(data, "designation", "Visitor"),
            "company": text(data, "company"),
            "purpose": text(data, "purpose"),
            "laptop": text(data, "laptop", "-"),
            "to_meet": text(data, "to_meet"),
            "department": text(data, "department"),
            "vehicle_number": text(data, "vehicle", "-"),
            "out_time": "",
            "out_date": "",
            "entered_by": session["user"],
            "created_at": now.isoformat(),
        }, photo, allow_second=data.get("allow_second") is True)
    except AlreadyInside as error:
        visitor = error.visitor
        return fail(
            "{} is already inside since {} {}.".format(
                visitor.get("name") or "This visitor",
                format_date(visitor.get("date")), format_time(visitor.get("in_time")),
            ),
            409, code="inside",
        )
    return jsonify({
        'status': 'success',
        'pass_id': saved["id"],
        'pass_no': saved["pass_no"],
        'date': now.strftime("%d-%m-%Y"),
        'in_time': now.strftime("%I:%M %p"),
        'photo_url': photo_url(saved),
    })


@app.route('/api/get_active_visitors', methods=['GET'])
def get_active_visitors():
    """Everyone who is inside now."""
    if not allowed('Security', *VIEWERS):
        return fail("Unauthorized", 403)
    now = datetime.now(IST)
    return jsonify([visit_view(row, now) for row in newest_first(get_store().visitors_inside())])


@app.route('/api/checkout_visitor', methods=['POST'])
def checkout_visitor():
    """Checks out a visitor, now or at a given date and time."""
    if not allowed('Security', 'Admin'):
        return fail("Unauthorized", 403)
    data = request.get_json(silent=True) or {}
    visitor_id = str(data.get('visitor_id') or '').strip()
    if not visitor_id or "/" in visitor_id:
        return fail("Visitor ID required")

    now = datetime.now(IST)
    exit_dt = now
    if data.get('custom_time'):
        try:
            out_time = datetime.strptime(str(data['custom_time']), "%H:%M").time()
        except ValueError:
            return fail("Invalid time format. Use HH:MM")
        try:
            out_date = date.fromisoformat(str(data['custom_date'])) if data.get('custom_date') else now.date()
        except ValueError:
            return fail("Invalid exit date.")
        exit_dt = IST.localize(datetime.combine(out_date, out_time))
        if exit_dt > now:
            return fail("Exit time cannot be in the future.")

    def after_entry(visitor):
        # The form only has minutes, so compare against the entry minute.
        entry_dt = _combine_visitor_entry_dt(visitor)
        if entry_dt and exit_dt < entry_dt.replace(second=0, microsecond=0):
            raise ExitRefused("Exit time cannot be before the entry time ({}).".format(
                entry_dt.strftime("%d-%m-%Y %I:%M %p")))

    try:
        visitor = get_store().check_out(visitor_id, after_entry, exit_dt)
    except ExitRefused as error:
        return fail(str(error))
    if not visitor:
        return fail("This visitor has already been checked out.", 404)
    return jsonify({'status': 'success', 'out_time': exit_dt.strftime("%I:%M %p")})


@app.route("/api/photo/<visitor_id>")
def get_visitor_photo(visitor_id):
    if not allowed('Security', *VIEWERS):
        return "Unauthorized", 403
    photo = get_store().get_photo(visitor_id)
    if not photo:
        return "Photo not found", 404
    return Response(photo["image"], mimetype=photo["mime_type"])


if __name__ == '__main__':
    app_port = int(os.getenv('PORT', '8080'))
    app_host = os.getenv('APP_HOST', '0.0.0.0')
    app.run(debug=os.getenv("FLASK_DEBUG", "").lower() == "true", host=app_host, port=app_port)
