"""Shared by the tests and run_local.py. Works only with the pretend Firebase."""
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
if not os.environ.get("FIRESTORE_EMULATOR_HOST") or not os.environ.get("FIREBASE_AUTH_EMULATOR_HOST"):
    sys.exit("This only runs with the pretend Firebase. See docs/HOW_TO_RUN.md.")
PROJECT = os.environ["FIREBASE_PROJECT_ID"] = "demo-gatepass"
os.environ["GOOGLE_CLOUD_PROJECT"] = PROJECT
# Each test group has its own empty database.
DATABASE = os.environ.get("FIRESTORE_DATABASE_ID") or "(default)"
os.environ.update(
    FLASK_SECRET_KEY="local-test-only", COOKIE_SECURE="false", FIREBASE_API_KEY="demo",
    FIREBASE_AUTH_DOMAIN="localhost", FIREBASE_APP_ID="demo",
)

STAFF = [
    ("admin@gatepass.test", "Anitha Admin", "Admin", "ADMIN"),
    ("principal@gatepass.test", "Prakash Principal", "Principal", "PRINCIPAL"),
    ("faculty.cse@gatepass.test", "Farida Faculty", "Faculty", "CSE"),
    ("faculty.it@gatepass.test", "Ganesh Faculty", "Faculty", "IT"),
    ("security@gatepass.test", "Suresh Security", "Security", "MAIN GATE"),
]


def call(url, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data, {"Content-Type": "application/json", "Authorization": "Bearer owner"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read() or b"{}")


def google_token(email, verified=True):
    """Signs in to the pretend Google and returns the token the browser would send."""
    host = os.environ["FIREBASE_AUTH_EMULATOR_HOST"]
    person = json.dumps({"sub": email, "email": email, "email_verified": verified})
    return call(
        f"http://{host}/identitytoolkit.googleapis.com/v1/accounts:signInWithIdp?key=demo",
        {"postBody": "id_token=" + urllib.request.quote(person) + "&providerId=google.com",
         "requestUri": "http://localhost", "returnSecureToken": True},
    )["idToken"]


def empty_database():
    host = os.environ["FIRESTORE_EMULATOR_HOST"]
    call(f"http://{host}/emulator/v1/projects/{PROJECT}/databases/{DATABASE}/documents",
         method="DELETE")


def add_staff(store):
    for email, name, role, department in STAFF:
        store.save_staff({"email": email, "name": name, "role": role, "department": department})
