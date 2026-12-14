import os
import base64
import binascii
import csv
import logging
import threading
import uuid
from datetime import date, datetime, time, timedelta
from dotenv import load_dotenv
from io import StringIO
import firebase_admin
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials as firebase_credentials
from firebase_admin import exceptions as firebase_exceptions
from flask import Flask, Response, jsonify, redirect, render_template, request, session
from google.auth.exceptions import GoogleAuthError
from gspread.exceptions import GSpreadException
from googleapiclient.errors import HttpError
from pytz import timezone
from requests.exceptions import RequestException

from drive_store import DriveConfigurationError, get_drive_store
from service_credentials import resolve_service_account
from sheets_store import SheetsConfigurationError, get_sheets_store

# Load env vars before anything else
if os.getenv("PYTHON_DOTENV_DISABLED") != "1":
    load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)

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

logger = logging.getLogger(__name__)
IST = timezone("Asia/Kolkata")
_firebase_app_lock = threading.Lock()


class FirebaseConfigurationError(RuntimeError):
    pass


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
    role_text = str(role_value or '').strip().lower()
    if role_text == 'admin':
        return 'Admin'
    if role_text == 'faculty':
        return 'Faculty'
    if role_text == 'security':
        return 'Security'
    return role_value


def get_dept_from_email(email):
    local_part = str(email or "").split("@", 1)[0]
    dept_code = local_part.split(".")[-1].lower()
    return DEPT_MAPPING.get(dept_code, "STAFF")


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
    if len(encoded) > 6 * 1024 * 1024:
        raise ValueError("Visitor photo exceeds the upload limit.")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("Visitor photo data is invalid.") from error
    mime_type, signature = mime_types[header]
    if not image_bytes.startswith(signature):
        raise ValueError("Visitor photo data does not match its image type.")
    if len(image_bytes) > 4 * 1024 * 1024:
        raise ValueError("Visitor photo exceeds the upload limit.")
    return image_bytes, mime_type


def _firebase_admin_auth():
    with _firebase_app_lock:
        try:
            firebase_admin.get_app()
        except ValueError:
            _, credentials_source = resolve_service_account(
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
            options = {}
            project_id = os.getenv("FIREBASE_PROJECT_ID")
            if project_id:
                options["projectId"] = project_id
            firebase_admin.initialize_app(
                firebase_credentials.Certificate(credentials_source), options
            )
    return firebase_auth


def _get_access_record(email):
    normalized_email = str(email or "").strip().lower()
    matching = [
        record for record in get_sheets_store().get_records("Access")
        if str(record.get("email") or "").strip().lower() == normalized_email
    ]
    if len(matching) > 1:
        raise SheetsConfigurationError(
            "The Access worksheet contains duplicate email addresses."
        )
    return matching[0] if matching else None


def _to_dashboard_booking(row):
    booking = dict(row)
    booking["booking_time"] = parse_datetime(booking.get("booking_time"))
    return booking


@app.errorhandler(SheetsConfigurationError)
@app.errorhandler(DriveConfigurationError)
@app.errorhandler(GSpreadException)
@app.errorhandler(GoogleAuthError)
@app.errorhandler(FirebaseConfigurationError)
@app.errorhandler(firebase_exceptions.FirebaseError)
@app.errorhandler(RequestException)
@app.errorhandler(HttpError)
def handle_cloud_storage_error(error):
    logger.error(
        "Google service request failed: %s",
        error,
        exc_info=(type(error), error, error.__traceback__),
    )
    if request.path.startswith("/api/"):
        return jsonify({"status": "error", "message": "Cloud service is unavailable."}), 503
    return "Cloud service is unavailable.", 503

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
    )


@app.route('/api/health', methods=['GET'])
def api_health():
    """Return non-sensitive readiness checks for Firebase and Google Sheets."""
    firebase_web_keys = (
        "FIREBASE_API_KEY",
        "FIREBASE_AUTH_DOMAIN",
        "FIREBASE_PROJECT_ID",
        "FIREBASE_APP_ID",
    )
    checks = {
        "firebase_web": all(bool(os.getenv(k, "").strip()) for k in firebase_web_keys),
        "firebase_admin": False,
        "access_sheet": False,
    }
    errors = {}
    try:
        _firebase_admin_auth()
        checks["firebase_admin"] = True
    except (
        FirebaseConfigurationError,
        FileNotFoundError,
        ValueError,
        firebase_exceptions.FirebaseError,
        GoogleAuthError,
    ) as error:
        logger.exception("Health check: Firebase Admin failed")
        errors["firebase_admin"] = type(error).__name__

    try:
        get_sheets_store().get_records("Access")
        checks["access_sheet"] = True
    except (
        SheetsConfigurationError,
        GSpreadException,
        GoogleAuthError,
        RequestException,
        HttpError,
    ) as error:
        logger.exception("Health check: Access sheet lookup failed")
        errors["access_sheet"] = type(error).__name__

    all_ok = all(checks.values())
    return jsonify({
        "status": "ok" if all_ok else "degraded",
        "checks": checks,
        "errors": errors,
    }), (200 if all_ok else 503)

@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json(silent=True) or {}
    id_token = str(data.get("idToken") or "").strip()
    if not id_token:
        return jsonify({"status": "error", "message": "Google sign-in token is required."}), 400

    try:
        auth = _firebase_admin_auth()
    except (
        FirebaseConfigurationError,
        FileNotFoundError,
        ValueError,
        firebase_exceptions.FirebaseError,
        GoogleAuthError,
    ):
        logger.exception("Firebase Admin SDK is not configured")
        return jsonify({"status": "error", "message": "Sign-in is temporarily unavailable."}), 503

    try:
        decoded_token = auth.verify_id_token(id_token, check_revoked=True)
    except (ValueError, firebase_exceptions.FirebaseError):
        logger.exception("Firebase ID token verification failed")
        return jsonify({"status": "error", "message": "Google sign-in could not be verified."}), 401

    email = str(decoded_token.get("email") or "").strip().lower()
    if decoded_token.get("email_verified") is not True:
        return jsonify({"status": "error", "message": "Verify your Google email before signing in."}), 403
    try:
        access_record = _get_access_record(email)
    except (SheetsConfigurationError, GSpreadException, GoogleAuthError):
        logger.exception("Could not read the Access worksheet")
        return jsonify({"status": "error", "message": "Sign-in is temporarily unavailable."}), 503

    if not access_record:
        return jsonify({
            "status": "error",
            "message": "Your email is not listed in the Access worksheet.",
        }), 403

    access_role = normalize_role(access_record.get("role"))
    if access_role in ("Admin", "Security", "Faculty"):
        role = access_role
    else:
        return jsonify({"status": "error", "message": "Your account has no valid application role."}), 403

    name = str(access_record.get("name") or "").strip()
    name = name or str(decoded_token.get("name") or email)
    session.clear()
    session.permanent = True
    session["user"] = email
    session["role"] = role
    session["name"] = name
    session["dept"] = (
        str(access_record.get("department") or "").strip()
        or get_dept_from_email(email)
    )
    session["user_id"] = str(decoded_token.get("uid") or email)
    return jsonify({"status": "success", "redirect": "/dashboard"})


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")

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
        if not row.get("out_time"):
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


@app.route('/dashboard')
def dashboard():
    if 'user' not in session:
        return redirect('/')
    
    role = session['role']

    if role == 'Security':
        return render_template('security_dashboard.html')
    
    elif role == 'Faculty':
        return render_template('faculty_dashboard.html')
    
    elif role == 'Admin':
        store = get_sheets_store()
        now_ist = datetime.now(IST)
        today_date = now_ist.date()
        visitor_rows = store.get_records("Visitors")
        visitor_rows.sort(
            key=lambda row: datetime_sort_key(row.get("created_at")),
            reverse=True,
        )
        visitors_data = [
            {
                "id": row.get("id", ""),
                "date": format_date(row.get("date")),
                "in_time": format_time(row.get("in_time")),
                "mobile": row.get("mobile", ""),
                "name": row.get("name", ""),
                "designation": row.get("designation", "") or "Visitor",
                "company": row.get("company", ""),
                "laptop": row.get("laptop") or "-",
                "to_meet": row.get("to_meet", ""),
                "department": row.get("department", ""),
                "out_time": format_time(row.get("out_time")),
                "entered_by": row.get("entered_by", ""),
                "vehicle_number": row.get("vehicle_number") or "-",
                "photo_url": "/api/photo/{}".format(row.get("id")) if row.get("photo_file_id") else "",
            }
            for row in visitor_rows[:50]
        ]

        active_visitors = []
        today_rows = []
        week_rows = []
        today_checkouts = 0
        previous_day_open = 0
        week_cutoff = today_date - timedelta(days=6)
        departments = set()
        designations = set()

        for row in visitor_rows:
            dept = str(row.get("department") or "").strip()
            if dept:
                departments.add(dept)
            desig = str(row.get("designation") or "").strip()
            if desig:
                designations.add(desig)

            parsed_date = parse_datetime(row.get("date"))
            row_date = parsed_date.date() if parsed_date else None
            if row_date == today_date:
                today_rows.append(row)
                if row.get("out_time"):
                    today_checkouts += 1
            if row_date and week_cutoff <= row_date <= today_date:
                week_rows.append(row)

            if not row.get("out_time"):
                is_prev_day = bool(row_date and row_date < today_date)
                if is_prev_day:
                    previous_day_open += 1
                active_visitors.append({
                    "id": row.get("id", ""),
                    "date": format_date(row.get("date")),
                    "in_time": format_time(row.get("in_time")),
                    "mobile": row.get("mobile", ""),
                    "name": row.get("name", ""),
                    "designation": row.get("designation") or "Visitor",
                    "company": row.get("company", ""),
                    "vehicle_number": row.get("vehicle_number") or "-",
                    "laptop": row.get("laptop") or "-",
                    "to_meet": row.get("to_meet", ""),
                    "department": row.get("department", ""),
                    "duration": _format_duration_inside(row, now_ist),
                    "is_previous_day": is_prev_day,
                    "photo_url": "/api/photo/{}".format(row.get("id")) if row.get("photo_file_id") else "",
                })

        booking_rows = store.get_records("Bookings")
        booking_rows.sort(
            key=lambda row: datetime_sort_key(row.get("booking_time")),
            reverse=True,
        )
        upcoming_bookings = [
            _to_dashboard_booking(row)
            for row in booking_rows
            if str(row.get("status", "")).lower() == "pending"
        ]
        past_bookings = [
            _to_dashboard_booking(row)
            for row in booking_rows
            if str(row.get("status", "")).lower() != "pending"
        ][:50]

        access_users = []
        for row in store.get_records("Access"):
            email = str(row.get("email") or "").strip()
            role_val = normalize_role(row.get("role"))
            if not email and not role_val:
                continue
            dept_val = str(row.get("department") or "").strip() or get_dept_from_email(email)
            if dept_val:
                departments.add(dept_val)
            access_users.append({
                "email": email,
                "name": str(row.get("name") or "").strip() or "-",
                "role": role_val or "-",
                "department": dept_val,
            })
        access_users.sort(key=lambda u: (u["role"], u["name"].lower(), u["email"].lower()))

        admin_stats = {
            "active_count": len(active_visitors),
            "today_entries": len(today_rows),
            "today_checkouts": today_checkouts,
            "pending_bookings": len(upcoming_bookings),
            "previous_day_open": previous_day_open,
            "total_visits": len(visitor_rows),
        }
        analytics = {
            "today": _compute_analytics_bucket(today_rows),
            "week": _compute_analytics_bucket(week_rows),
            "all": _compute_analytics_bucket(visitor_rows),
        }

        return render_template(
            'admin_dashboard.html',
            visitors=visitors_data,
            active_visitors=active_visitors,
            bookings=upcoming_bookings,
            past_bookings=past_bookings,
            admin_stats=admin_stats,
            analytics=analytics,
            access_users=access_users,
            department_options=sorted(departments),
            designation_options=sorted(designations or {"Visitor", "Parent", "Student", "Vendor", "Guest"}),
        )
    
    return "Unknown Role"

@app.route('/api/book_visitor', methods=['POST'])
def book_visitor():
    if session.get('role') not in ['Faculty', 'Admin']:
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
    
    data = request.get_json(silent=True) or {}
    mobile = str(data.get('mobile') or '').strip()
    visitor_name = str(data.get('name') or '').strip()
    purpose = str(data.get('purpose') or '').strip()
    if not mobile or not visitor_name or not purpose:
        return jsonify({'status': 'error', 'message': 'Name, mobile, and purpose are required.'}), 400
    
    store = get_sheets_store()
    
    if session['role'] == 'Admin':
        host_name = str(data.get('to_meet') or '').strip() or session['name']
        host_dept = str(data.get('department') or '').strip() or 'ADMIN'
        booked_by_email = session['user']
    else:
        host_name = session['name']
        host_dept = session.get('dept') or get_dept_from_email(session['user'])
        booked_by_email = session['user']
    
    with store.locked():
        bookings = store.get_records("Bookings")
        duplicate = any(
            str(row.get("visitor_mobile") or "").strip() == mobile
            and str(row.get("status") or "").strip().lower() == "pending"
            for row in bookings
        )
        if duplicate:
            return jsonify({'status': 'error', 'message': 'Duplicate: Visitor has pending booking.'})

        now = datetime.now(IST).isoformat()
        store.append_record("Bookings", {
            "id": uuid.uuid4().hex,
            "booking_time": now,
            "booked_by_email": booked_by_email,
            "host_name": host_name,
            "host_department": host_dept,
            "visitor_mobile": mobile,
            "visitor_name": visitor_name,
            "purpose": purpose,
            "status": "Pending",
            "company": data.get("company") or "-",
            "vehicle_number": data.get("vehicle") or "-",
            "created_at": now,
            "updated_at": now,
        })
    return jsonify({'status': 'success'})

@app.route('/api/faculty/bookings', methods=['GET'])
def faculty_bookings():
    if session.get('role') not in ('Faculty', 'Admin'):
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403

    user_email = str(session.get('user') or '').strip().lower()
    rows = [
        row for row in get_sheets_store().get_records("Bookings")
        if str(row.get("booked_by_email") or "").strip().lower() == user_email
    ]
    rows.sort(
        key=lambda row: datetime_sort_key(row.get("booking_time")),
        reverse=True,
    )

    bookings = []
    summary = {"pending": 0, "arrived": 0, "cancelled": 0, "total": len(rows)}
    for row in rows:
        status_raw = str(row.get("status") or "Pending").strip()
        status_key = status_raw.lower()
        if status_key in summary:
            summary[status_key] += 1
        booking_dt = parse_datetime(row.get("booking_time"))
        bookings.append({
            "id": row.get("id", ""),
            "date": booking_dt.strftime("%d-%m-%Y") if booking_dt else "",
            "time": booking_dt.strftime("%I:%M %p") if booking_dt else "",
            "visitor_name": row.get("visitor_name", ""),
            "visitor_mobile": row.get("visitor_mobile", ""),
            "company": row.get("company") or "-",
            "vehicle_number": row.get("vehicle_number") or "-",
            "purpose": row.get("purpose", ""),
            "host_name": row.get("host_name", ""),
            "host_department": row.get("host_department", ""),
            "status": status_raw,
        })

    return jsonify({"status": "success", "bookings": bookings, "summary": summary})


@app.route('/api/bookings/cancel', methods=['POST'])
def cancel_booking():
    role = session.get('role')
    if role not in ('Faculty', 'Admin'):
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403

    data = request.get_json(silent=True) or {}
    booking_id = str(data.get('booking_id') or '').strip()
    if not booking_id:
        return jsonify({'status': 'error', 'message': 'Booking ID is required.'}), 400

    store = get_sheets_store()
    with store.locked():
        booking = next(
            (
                row for row in store.get_records("Bookings")
                if str(row.get("id") or "").strip() == booking_id
            ),
            None,
        )
        if not booking:
            return jsonify({'status': 'error', 'message': 'Booking not found.'}), 404
        if role == 'Faculty':
            owner = str(booking.get("booked_by_email") or "").strip().lower()
            if owner != str(session.get("user") or "").strip().lower():
                return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
        if str(booking.get("status") or "").strip().lower() != "pending":
            return jsonify({'status': 'error', 'message': 'Only pending bookings can be cancelled.'}), 400

        updated = store.update_record(
            "Bookings",
            "id",
            booking_id,
            {"status": "Cancelled", "updated_at": datetime.now(IST).isoformat()},
        )
        if not updated:
            return jsonify({'status': 'error', 'message': 'Could not update booking.'}), 503

    return jsonify({'status': 'success'})


@app.route('/api/security/stats', methods=['GET'])
def security_stats():
    if session.get('role') != 'Security':
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403

    store = get_sheets_store()
    today_date = datetime.now(IST).date()
    visitor_rows = store.get_records("Visitors")
    booking_rows = store.get_records("Bookings")

    pending_count = sum(
        1 for row in booking_rows
        if str(row.get("status") or "").strip().lower() == "pending"
    )
    active_count = sum(1 for row in visitor_rows if not row.get("out_time"))
    today_entries = sum(
        1 for row in visitor_rows
        if (parsed := parse_datetime(row.get("date"))) and parsed.date() == today_date
    )

    return jsonify({
        "status": "success",
        "pending_bookings": pending_count,
        "active_visitors": active_count,
        "today_entries": today_entries,
    })


@app.route('/api/get_today_bookings', methods=['GET'])
def get_today_bookings():
    if session.get('role') != 'Security':
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403

    bookings = [
        row for row in get_sheets_store().get_records("Bookings")
        if str(row.get("status") or "").strip().lower() == "pending"
    ]
    bookings.sort(
        key=lambda row: datetime_sort_key(row.get("booking_time")),
        reverse=True,
    )
    
    result = []
    for row in bookings:
        booking_time = parse_datetime(row.get("booking_time"))
        result.append({
            'time': booking_time.strftime("%Y-%m-%d %H:%M:%S") if booking_time else '',
            'booked_by': row.get('host_name', ''),
            'dept': row.get('host_department', ''),
            'mobile': row.get('visitor_mobile', ''),
            'visitor': row.get('visitor_name', ''),
            'purpose': row.get('purpose', ''),
            'company': row.get('company') or '-',
            'vehicle_number': row.get('vehicle_number') or '-'
        })
    
    return jsonify(result)

def _filter_visitors_by_date(
    start_date_str,
    end_date_str,
    department="",
    designation="",
    status="",
    query="",
):
    try:
        start_dt = date.fromisoformat(str(start_date_str or "").strip())
        end_dt = date.fromisoformat(str(end_date_str or "").strip())
    except ValueError as error:
        raise ValueError("Select a valid date range.") from error
    if start_dt > end_dt:
        raise ValueError("Select a valid date range.")

    dept_filter = str(department or "").strip().lower()
    desig_filter = str(designation or "").strip().lower()
    status_filter = str(status or "").strip().lower()
    query_filter = str(query or "").strip().lower()

    matched = []
    for row in get_sheets_store().get_records("Visitors"):
        parsed = parse_datetime(row.get("date"))
        if not (parsed and start_dt <= parsed.date() <= end_dt):
            continue
        if dept_filter and str(row.get("department") or "").strip().lower() != dept_filter:
            continue
        if desig_filter and (str(row.get("designation") or "").strip() or "visitor").lower() != desig_filter:
            continue
        is_out = bool(str(row.get("out_time") or "").strip())
        if status_filter == "inside" and is_out:
            continue
        if status_filter == "out" and not is_out:
            continue
        if query_filter:
            searchable = " ".join([
                str(row.get("id") or ""),
                str(row.get("name") or ""),
                str(row.get("mobile") or ""),
                str(row.get("company") or ""),
                str(row.get("to_meet") or ""),
                str(row.get("vehicle_number") or ""),
            ]).lower()
            if query_filter not in searchable:
                continue
        matched.append((parsed.date(), row))
    matched.sort(
        key=lambda item: (item[0], str(item[1].get("in_time") or "")),
        reverse=True,
    )
    return [row for _, row in matched]


@app.route('/api/admin/filter_data', methods=['POST'])
def filter_data():
    if session.get('role') != 'Admin':
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
    
    data = request.get_json(silent=True) or {}
    try:
        filtered_rows = _filter_visitors_by_date(
            data.get('from'),
            data.get('to'),
            department=data.get('department', ''),
            designation=data.get('designation', ''),
            status=data.get('status', ''),
            query=data.get('q', ''),
        )
    except ValueError as error:
        return jsonify({'status': 'error', 'message': str(error)}), 400
    data_list = []
    inside_count = 0
    vehicle_count = 0
    laptop_count = 0
    for row in filtered_rows:
        if not row.get("out_time"):
            inside_count += 1
        vehicle = str(row.get("vehicle_number") or "").strip()
        if vehicle and vehicle != "-":
            vehicle_count += 1
        laptop = str(row.get("laptop") or "").strip()
        if laptop and laptop != "-":
            laptop_count += 1
        data_list.append([
            format_date(row.get('date')),
            format_time(row.get('in_time')),
            row.get('mobile', ''),
            row.get('name', ''),
            row.get('designation') or '',
            row.get('company') or '',
            row.get('laptop') or '-',
            row.get('to_meet', ''),
            row.get('department', ''),
            format_time(row.get('out_time')),
            row.get('entered_by') or '',
            row.get('vehicle_number') or '-',
            row.get('id', ''),
            "/api/photo/{}".format(row.get("id")) if row.get("photo_file_id") else ""
        ])
    
    headers = ['Date', 'In Time', 'Mobile', 'Name', 'Designation', 'Company', 
               'Laptop', 'To Meet', 'Department', 'Out Time', 'Entered By', 'Vehicle', 'ID', 'Photo URL']
    
    return jsonify({
        'status': 'success',
        'headers': headers,
        'data': data_list,
        'summary': {
            'total': len(filtered_rows),
            'inside': inside_count,
            'vehicles': vehicle_count,
            'laptops': laptop_count,
        },
    })

@app.route('/api/admin/download_report', methods=['GET'])
def download_report():
    if session.get('role') != 'Admin':
        return "Unauthorized", 403
    
    start_date = request.args.get('from')
    end_date = request.args.get('to')
    try:
        rows = _filter_visitors_by_date(
            start_date,
            end_date,
            department=request.args.get('department', ''),
            designation=request.args.get('designation', ''),
            status=request.args.get('status', ''),
            query=request.args.get('q', ''),
        )
    except ValueError:
        return "Invalid date range", 400
    
    si = StringIO()
    cw = csv.writer(si)
    
    # Header row
    cw.writerow(['Date', 'In Time', 'Mobile', 'Name', 'Designation', 'Company', 
                 'Laptop', 'To Meet', 'Department', 'Photo URL', 'Out Time', 'Entered By', 'Vehicle'])
    
    # Data rows
    for row in rows:
        cw.writerow([
            format_date(row.get('date')),
            format_time(row.get('in_time')),
            row.get('mobile', ''),
            row.get('name', ''),
            row.get('designation') or '',
            row.get('company') or '',
            row.get('laptop') or '-',
            row.get('to_meet', ''),
            row.get('department', ''),
            "/api/photo/{}".format(row.get("id")) if row.get("photo_file_id") else "",
            format_time(row.get('out_time')),
            row.get('entered_by') or '',
            row.get('vehicle_number') or '-'
        ])
    
    output = si.getvalue()
    return Response(
        output,
        mimetype="text/csv",
        headers={"Content-disposition": f"attachment; filename=Visitor_Report_{start_date}_to_{end_date}.csv"}
    )

@app.route('/api/check_visitor', methods=['GET'])
def check_visitor():
    if session.get("role") not in ("Faculty", "Admin", "Security"):
        return jsonify({"status": "error", "message": "Unauthorized"}), 403
    mobile = str(request.args.get('mobile') or '').strip()
    if not mobile:
        return jsonify({'found': False})

    bookings = [
        row for row in get_sheets_store().get_records("Bookings")
        if str(row.get("visitor_mobile") or "").strip() == mobile
        and str(row.get("status") or "").strip().lower() == "pending"
    ]
    bookings.sort(
        key=lambda row: datetime_sort_key(row.get("booking_time")),
        reverse=True,
    )
    if bookings:
        row = bookings[0]
        return jsonify({
            'found': True,
            'is_booking': True,
            'name': row.get('visitor_name', ''),
            'purpose': row.get('purpose', ''),
            'booked_by': row.get('host_name', ''),
            'department': row.get('host_department', ''),
            'company': row.get('company') or '-',
            'vehicle': row.get('vehicle_number') or '',
            'to_meet': row.get('host_name', '')
        })
    
    visitors = [
        row for row in get_sheets_store().get_records("Visitors")
        if str(row.get("mobile") or "").strip() == mobile
    ]
    visitors.sort(
        key=lambda row: datetime_sort_key(row.get("created_at")),
        reverse=True,
    )
    if visitors:
        row = visitors[0]
        return jsonify({
            'found': True,
            'is_booking': False,
            'name': row.get('name', ''),
            'designation': row.get('designation') or '',
            'company': row.get('company') or '',
            'laptop': row.get('laptop') or '-',
            'to_meet': row.get('to_meet', ''),
            'department': row.get('department', ''),
            'vehicle': row.get('vehicle_number') or ''
        })
    
    return jsonify({'found': False})

@app.route('/api/entry', methods=['POST'])
def entry():
    if session.get('role') != 'Security':
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403

    try:
        data = request.get_json(silent=True) or {}
        required = ("mobile", "name", "to_meet", "department")
        if any(not str(data.get(field) or "").strip() for field in required):
            return jsonify({'status': 'error', 'message': 'Name, mobile, host, and department are required.'}), 400

        image_bytes = None
        mime_type = ""
        if data.get("image"):
            try:
                image_bytes, mime_type = decode_photo_data_url(data["image"])
            except ValueError as error:
                return jsonify({'status': 'error', 'message': str(error)}), 400

        now = datetime.now(IST)
        visitor_id = uuid.uuid4().hex
        store = get_sheets_store()
        visitor_record = {
            "id": visitor_id,
            "date": now.date().isoformat(),
            "in_time": now.time().replace(microsecond=0).isoformat(),
            "mobile": str(data["mobile"]).strip(),
            "name": str(data["name"]).strip(),
            "designation": str(data.get("designation") or "Visitor").strip(),
            "company": str(data.get("company") or "").strip(),
            "laptop": str(data.get("laptop") or "-").strip(),
            "to_meet": str(data["to_meet"]).strip(),
            "department": str(data["department"]).strip(),
            "out_time": "",
            "entered_by": session["user"],
            "vehicle_number": str(data.get("vehicle") or "-").strip(),
            "photo_url": "",
            "photo_file_id": "",
            "photo_mime_type": "",
            "photo_number": "",
            "photo_folder_name": "",
            "created_at": now.isoformat(),
        }

        try:
            with store.locked():
                store.append_record("Visitors", visitor_record)
        except (
            SheetsConfigurationError,
            GSpreadException,
            GoogleAuthError,
            RequestException,
        ):
            logger.exception("Could not save visitor entry to Google Sheets")
            return jsonify({
                'status': 'error',
                'message': 'Could not save visitor entry to Google Sheets.',
            }), 503

        warnings = []
        try:
            with store.locked():
                pending_bookings = [
                    row for row in store.get_records("Bookings")
                    if str(row.get("visitor_mobile") or "").strip()
                    == str(data["mobile"]).strip()
                    and str(row.get("status") or "").strip().lower() == "pending"
                ]
                for booking in pending_bookings:
                    updated = store.update_record(
                        "Bookings", "id", booking.get("id"),
                        {"status": "Arrived", "updated_at": now.isoformat()},
                    )
                    if not updated:
                        warnings.append(
                            "Visitor saved, but a matching booking could not be updated."
                        )
        except (
            SheetsConfigurationError,
            GSpreadException,
            GoogleAuthError,
            RequestException,
        ):
            logger.exception("Visitor saved, but pending booking status could not be updated")
            warnings.append(
                "Visitor saved, but pending booking status could not be updated."
            )

        photo_file_id = None
        photo_number = None
        photo_warning = ""
        if image_bytes is not None:
            try:
                photo_file_id, photo_number = get_drive_store().upload_photo(
                    image_bytes, mime_type, now.strftime("%d-%m-%Y")
                )
                photo_updates = {
                    "photo_url": "/api/photo/{}".format(visitor_id),
                    "photo_file_id": photo_file_id,
                    "photo_mime_type": mime_type,
                    "photo_number": photo_number,
                    "photo_folder_name": now.strftime("%d-%m-%Y"),
                }
                with store.locked():
                    if not store.update_record(
                        "Visitors", "id", visitor_id, photo_updates
                    ):
                        raise SheetsConfigurationError(
                            "Visitor was saved but its photo reference could not be updated."
                        )
            except (
                DriveConfigurationError,
                SheetsConfigurationError,
                GSpreadException,
                GoogleAuthError,
                HttpError,
                RequestException,
            ) as error:
                logger.exception("Visitor saved, but photo storage failed")
                if photo_file_id:
                    try:
                        get_drive_store().delete_photo(photo_file_id)
                    except (
                        DriveConfigurationError,
                        GoogleAuthError,
                        HttpError,
                        RequestException,
                    ):
                        logger.exception("Could not remove an unreferenced Drive photo")
                photo_warning = (
                    "Visitor saved to Google Sheets, but the photo was not stored. "
                    "{}".format(error)
                    if isinstance(error, DriveConfigurationError)
                    else "Visitor saved to Google Sheets, but the photo could not be stored."
                )

        return jsonify({
            'status': 'success',
            'pass_id': visitor_id,
            'date': now.strftime("%d-%m-%Y"),
            'in_time': now.strftime("%I:%M %p"),
            'photo_number': photo_number,
            'photo_url': (
                '/api/photo/{}'.format(visitor_id) if photo_file_id else ''
            ),
            'warning': " ".join(warnings + ([photo_warning] if photo_warning else [])),
        })
    except Exception:
        logger.exception("Unexpected error while creating visitor entry")
        return jsonify({
            'status': 'error',
            'message': 'An unexpected error occurred while saving the visitor entry.',
        }), 500

@app.route('/api/exit', methods=['POST'])
def exit_visitor():
    if session.get('role') != 'Security':
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
    data = request.get_json(silent=True) or {}
    mobile = str(data.get('mobile') or '').strip()
    if not mobile:
        return jsonify({'status': 'error', 'message': 'Mobile number is required.'}), 400
    
    try:
        store = get_sheets_store()
        with store.locked():
            matching = [
                row for row in store.get_records("Visitors")
                if str(row.get("mobile") or "").strip() == mobile
            ]
            matching.sort(
                key=lambda row: datetime_sort_key(row.get("created_at")),
                reverse=True,
            )
            active = [row for row in matching if not row.get("out_time")]
            if not active:
                if matching and matching[0].get("out_time"):
                    return jsonify({
                        'status': 'error',
                        'message': "Already OUT (Time: {})".format(
                            format_time(matching[0].get("out_time"))
                        )
                    })
                return jsonify({'status': 'error', 'message': 'Visitor not found.'})

            out_time = datetime.now(IST).time().replace(microsecond=0).isoformat()
            updated = store.update_record(
                "Visitors", "id", active[0].get("id"), {"out_time": out_time}
            )
            if not updated:
                return jsonify({'status': 'error', 'message': 'Visitor record could not be updated.'}), 503
        
        return jsonify({
            'status': 'success',
            'out_time': format_time(out_time)
        })
        
    except (SheetsConfigurationError, GSpreadException, GoogleAuthError, RequestException):
        logger.exception("Could not check out visitor")
        return jsonify({'status': 'error', 'message': 'Could not check out visitor.'}), 503

@app.route('/api/get_active_visitors', methods=['GET'])
def get_active_visitors():
    """Get all visitors currently inside (no exit time)"""
    if session.get('role') not in ('Security', 'Admin'):
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
    
    try:
        now_ist = datetime.now(IST)
        today_date = now_ist.date()
        active_visitors = [
            visitor for visitor in get_sheets_store().get_records("Visitors")
            if not visitor.get("out_time")
        ]
        active_visitors.sort(
            key=lambda visitor: datetime_sort_key(visitor.get("created_at")),
            reverse=True,
        )
        
        result = []
        for visitor in active_visitors:
            parsed_date = parse_datetime(visitor.get("date"))
            is_prev_day = bool(parsed_date and parsed_date.date() < today_date)
            result.append({
                'id': visitor.get('id', ''),
                'date': format_date(visitor.get('date')),
                'name': visitor.get('name', ''),
                'company': visitor.get('company') or '-',
                'vehicle_number': visitor.get('vehicle_number') or '-',
                'to_meet': visitor.get('to_meet', ''),
                'department': visitor.get('department', ''),
                'entry_time': format_time(visitor.get('in_time')),
                'duration': _format_duration_inside(visitor, now_ist),
                'is_previous_day': is_prev_day,
                'mobile': visitor.get('mobile', ''),
                'photo_url': '/api/photo/{}'.format(visitor.get('id')) if visitor.get('photo_file_id') else ''
            })
        
        return jsonify(result)
    
    except (SheetsConfigurationError, GSpreadException, GoogleAuthError, RequestException):
        logger.exception("Could not load active visitors")
        return jsonify({'status': 'error', 'message': 'Could not load active visitors.'}), 503

@app.route('/api/checkout_visitor', methods=['POST'])
def checkout_visitor():
    """Check out a visitor by ID with optional custom time"""
    if session.get('role') not in ('Security', 'Admin'):
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
    
    try:
        data = request.get_json(silent=True) or {}
        visitor_id = str(data.get('visitor_id') or '').strip()
        custom_time = data.get('custom_time')  # Optional: HH:MM format
        
        if not visitor_id:
            return jsonify({'status': 'error', 'message': 'Visitor ID required'}), 400
        
        # Determine exit time
        if custom_time:
            # Parse custom time (format: HH:MM from time input)
            try:
                time_parts = custom_time.split(':')
                hour = int(time_parts[0])
                minute = int(time_parts[1])
                
                # Validate time
                if hour < 0 or hour > 23 or minute < 0 or minute > 59:
                    return jsonify({'status': 'error', 'message': 'Invalid time format'}), 400
                
                out_time = time(hour, minute, 0)
            except (TypeError, ValueError, IndexError):
                return jsonify({'status': 'error', 'message': 'Invalid time format. Use HH:MM'}), 400
        else:
            out_time = datetime.now(IST).time().replace(microsecond=0)
        
        store = get_sheets_store()
        with store.locked():
            visitor = next(
                (
                    row for row in store.get_records("Visitors")
                    if str(row.get("id") or "").strip() == visitor_id
                ),
                None,
            )
            if not visitor or visitor.get("out_time"):
                return jsonify({'status': 'error', 'message': 'Active visitor record not found.'}), 404

            updated = store.update_record(
                "Visitors", "id", visitor_id, {"out_time": out_time.isoformat()}
            )
            if not updated:
                return jsonify({'status': 'error', 'message': 'Active visitor record not found.'}), 404
        
        return jsonify({
            'status': 'success',
            'out_time': out_time.strftime("%I:%M %p")
        })
        
    except (SheetsConfigurationError, GSpreadException, GoogleAuthError, RequestException):
        logger.exception("Could not check out visitor by ID")
        return jsonify({'status': 'error', 'message': 'Could not check out visitor.'}), 503


@app.route("/api/photo/<visitor_id>")
def get_visitor_photo(visitor_id):
    if session.get("role") not in ("Admin", "Security"):
        return "Unauthorized", 403

    visitors = get_sheets_store().get_records("Visitors")
    visitor = next(
        (
            row for row in visitors
            if str(row.get("id") or "").strip() == visitor_id
        ),
        None,
    )
    if not visitor or not visitor.get("photo_file_id"):
        return "Photo not found", 404

    image = get_drive_store().download_photo(visitor["photo_file_id"])
    mime_type = visitor.get("photo_mime_type")
    if mime_type not in ("image/jpeg", "image/png"):
        mime_type = "image/jpeg"
    response = Response(image, mimetype=mime_type)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


if __name__ == '__main__':
    app_port = int(os.getenv('PORT', '8080'))
    app_host = os.getenv('APP_HOST', '0.0.0.0')
    app.run(debug=os.getenv("FLASK_DEBUG", "").lower() == "true", host=app_host, port=app_port)
