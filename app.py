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
                "designation": row.get("designation", ""),
                "company": row.get("company", ""),
                "laptop": row.get("laptop") or "-",
                "to_meet": row.get("to_meet", ""),
                "department": row.get("department", ""),
                "out_time": format_time(row.get("out_time")),
                "entered_by": row.get("entered_by", ""),
                "vehicle_number": row.get("vehicle_number") or "-",
                "photo_url": "/api/photo/{}".format(row.get("id")) if row.get("photo_file_id") else "",
            }
            for row in visitor_rows[:20]
        ]
        active_visitors = [
            {
                "id": row.get("id", ""),
                "date": format_date(row.get("date")),
                "in_time": format_time(row.get("in_time")),
                "mobile": row.get("mobile", ""),
                "name": row.get("name", ""),
                "company": row.get("company", ""),
                "to_meet": row.get("to_meet", ""),
                "department": row.get("department", ""),
                "photo_url": "/api/photo/{}".format(row.get("id")) if row.get("photo_file_id") else "",
            }
            for row in visitor_rows
            if not row.get("out_time")
        ]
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
        return render_template(
            'admin_dashboard.html',
            visitors=visitors_data,
            active_visitors=active_visitors,
            bookings=upcoming_bookings,
            past_bookings=past_bookings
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

def _filter_visitors_by_date(start_date_str, end_date_str):
    try:
        start_dt = date.fromisoformat(str(start_date_str or "").strip())
        end_dt = date.fromisoformat(str(end_date_str or "").strip())
    except ValueError as error:
        raise ValueError("Select a valid date range.") from error
    if start_dt > end_dt:
        raise ValueError("Select a valid date range.")

    matched = []
    for row in get_sheets_store().get_records("Visitors"):
        parsed = parse_datetime(row.get("date"))
        if parsed and start_dt <= parsed.date() <= end_dt:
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
        filtered_rows = _filter_visitors_by_date(data.get('from'), data.get('to'))
    except ValueError as error:
        return jsonify({'status': 'error', 'message': str(error)}), 400
    data_list = []
    for row in filtered_rows:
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
        'data': data_list
    })

@app.route('/api/admin/download_report', methods=['GET'])
def download_report():
    if session.get('role') != 'Admin':
        return "Unauthorized", 403
    
    start_date = request.args.get('from')
    end_date = request.args.get('to')
    try:
        rows = _filter_visitors_by_date(start_date, end_date)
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
    if session.get('role') != 'Security':
        return jsonify({'status': 'error', 'message': 'Unauthorized'}), 403
    
    try:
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
            result.append({
                'id': visitor.get('id', ''),
                'name': visitor.get('name', ''),
                'company': visitor.get('company') or '-',
                'to_meet': visitor.get('to_meet', ''),
                'department': visitor.get('department', ''),
                'entry_time': format_time(visitor.get('in_time')),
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
    if session.get('role') != 'Security':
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
