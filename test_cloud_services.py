import os
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ.setdefault("FLASK_SECRET_KEY", "unit-test-secret")

import app as app_module
from drive_store import DriveConfigurationError, DriveStore
from sheets_store import SheetsConfigurationError, SheetsStore


class FirebaseLoginTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()
        self.auth = Mock()
        self.auth.verify_id_token.return_value = {
            "email": "faculty.cse@sritcbe.ac.in",
            "email_verified": True,
            "uid": "firebase-user-id",
        }
        self.member = {
            "email": "faculty.cse@sritcbe.ac.in",
            "name": "Faculty Member",
            "role": "Faculty",
            "department": "CSE",
        }

    def login(self, access_record=None):
        with patch.object(app_module, "_firebase_admin_auth", return_value=self.auth):
            with patch.object(
                app_module, "_get_access_record", return_value=access_record
            ):
                return self.client.post(
                    "/api/login", json={"idToken": "valid-token"}
                )

    def test_verified_access_record_sets_role_name_and_department(self):
        response = self.login(self.member)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["redirect"], "/dashboard")
        with self.client.session_transaction() as session:
            self.assertEqual(session["user"], self.member["email"])
            self.assertEqual(session["role"], "Faculty")
            self.assertEqual(session["name"], "Faculty Member")
            self.assertEqual(session["dept"], "CSE")

    def test_unverified_email_is_denied_before_access_lookup(self):
        self.auth.verify_id_token.return_value["email_verified"] = False
        with patch.object(app_module, "_firebase_admin_auth", return_value=self.auth):
            with patch.object(app_module, "_get_access_record") as lookup:
                response = self.client.post(
                    "/api/login", json={"idToken": "valid-token"}
                )

        self.assertEqual(response.status_code, 403)
        lookup.assert_not_called()

    def test_any_verified_email_can_sign_in_when_listed_in_access_sheet(self):
        email = "person@example.com"
        self.auth.verify_id_token.return_value["email"] = email
        member = dict(self.member, email=email, role="Faculty")

        response = self.login(member)

        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as session:
            self.assertEqual(session["user"], email)

    def test_unlisted_email_is_denied_regardless_of_domain(self):
        self.auth.verify_id_token.return_value["email"] = "person@example.com"
        with patch.object(app_module, "_firebase_admin_auth", return_value=self.auth):
            with patch.object(
                app_module, "_get_access_record", return_value=None
            ) as lookup:
                response = self.client.post(
                    "/api/login", json={"idToken": "valid-token"}
                )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.get_json()["message"],
            "Your email is not listed in the Access worksheet.",
        )
        lookup.assert_called_once_with("person@example.com")

    def test_email_missing_from_access_sheet_is_denied(self):
        response = self.login(None)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.get_json()["message"],
            "Your email is not listed in the Access worksheet.",
        )

    def test_access_record_without_valid_role_is_denied(self):
        response = self.login(dict(self.member, role=""))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.get_json()["message"],
            "Your account has no valid application role.",
        )

    def test_access_record_assigns_security_role(self):
        response = self.login(dict(self.member, role="Security"))

        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as session:
            self.assertEqual(session["role"], "Security")

    def test_spreadsheet_permission_error_returns_json_unavailable_response(self):
        store = SheetsStore()
        client = Mock()
        client.open_by_key.side_effect = PermissionError

        with patch.object(app_module, "_firebase_admin_auth", return_value=self.auth):
            with patch.object(app_module, "get_sheets_store", return_value=store):
                with patch("sheets_store.gspread.service_account", return_value=client):
                    with patch.dict(os.environ, {
                        "GOOGLE_SERVICE_ACCOUNT_FILE": __file__,
                        "GOOGLE_ACCESS_SHEET_ID": "access-id",
                    }):
                        response = self.client.post(
                            "/api/login", json={"idToken": "valid-token"}
                        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["status"], "error")
        self.assertEqual(
            response.get_json()["message"], "Sign-in is temporarily unavailable."
        )

    def test_login_page_renders_when_firebase_config_is_missing(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"listed in the Access sheet", response.data)
        self.assertIn(b"Google sign-in is not configured", response.data)
        self.assertIn(b"FIREBASE_API_KEY", response.data)
        self.assertIn(b"FIREBASE_AUTH_DOMAIN", response.data)
        self.assertIn(b"FIREBASE_APP_ID", response.data)

    def test_login_page_includes_firebase_sdk_when_configured(self):
        config = {
            "FIREBASE_API_KEY": "public-api-key",
            "FIREBASE_AUTH_DOMAIN": "example.firebaseapp.com",
            "FIREBASE_PROJECT_ID": "example-project",
            "FIREBASE_APP_ID": "example-app",
        }
        with patch.dict(os.environ, config):
            response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"firebase.initializeApp", response.data)

    def test_security_dashboard_supports_camera_capture_and_photo_display(self):
        with self.client.session_transaction() as session:
            session["user"] = "security@sritcbe.ac.in"
            session["role"] = "Security"

        response = self.client.get("/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"New Entry", response.data)
        self.assertIn(b"Capture photo", response.data)
        self.assertIn(b"getUserMedia", response.data)
        self.assertIn(b"Visitor Photo", response.data)

    def test_admin_dashboard_renders_from_empty_sheets(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["user"] = "admin@sritcbe.ac.in"
            session["role"] = "Admin"
        store = Mock()
        store.get_records.return_value = []

        with patch.object(app_module, "get_sheets_store", return_value=store):
            response = client.get("/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Admin Console", response.data)


class VercelAndBugfixTests(unittest.TestCase):
    def test_sheets_store_accepts_json_env_credentials(self):
        import json as _json
        store = SheetsStore()
        client = Mock()
        sa_info = {
            "type": "service_account",
            "project_id": "demo-project",
            "private_key": "-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----\\n",
            "client_email": "svc@demo-project.iam.gserviceaccount.com",
        }
        with patch.dict(
            os.environ,
            {
                "GOOGLE_SERVICE_ACCOUNT_JSON": _json.dumps(sa_info),
                "GOOGLE_ACCESS_SHEET_ID": "access-id",
            },
            clear=False,
        ):
            with patch(
                "sheets_store.gspread.service_account_from_dict", return_value=client
            ) as from_dict:
                store._open_spreadsheet("Access")

        passed_info = from_dict.call_args.args[0]
        self.assertEqual(passed_info["project_id"], "demo-project")
        self.assertIn("\n", passed_info["private_key"])
        client.open_by_key.assert_called_once_with("access-id")

    def test_drive_store_accepts_base64_json_env_credentials(self):
        import json as _json
        store = DriveStore()
        sa_info = {
            "type": "service_account",
            "project_id": "demo-project",
            "private_key": "key",
            "client_email": "svc@demo-project.iam.gserviceaccount.com",
        }
        encoded = app_module.base64.b64encode(_json.dumps(sa_info).encode()).decode()
        with patch.dict(
            os.environ,
            {"GOOGLE_SERVICE_ACCOUNT_JSON": encoded},
            clear=False,
        ):
            with patch(
                "drive_store.service_account.Credentials.from_service_account_info"
            ) as from_info:
                with patch("drive_store.build", return_value=Mock()):
                    store._get_service()

        from_info.assert_called_once()
        self.assertEqual(from_info.call_args.args[0]["project_id"], "demo-project")

    def test_entry_returns_json_500_on_unexpected_error(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Security"
            session["user"] = "security@sritcbe.ac.in"

        with patch.object(
            app_module, "get_sheets_store", side_effect=RuntimeError("boom")
        ):
            response = client.post(
                "/api/entry",
                json={
                    "mobile": "9876543210",
                    "name": "Visitor",
                    "to_meet": "Faculty",
                    "department": "CSE",
                },
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()["status"], "error")

    def test_admin_filter_data_handles_iso_and_ddmmyyyy_dates(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Admin"
            session["user"] = "admin@sritcbe.ac.in"

        fake_store = Mock()
        fake_store.get_records.return_value = [
            {
                "id": "v1",
                "date": "2026-12-14",
                "in_time": "09:30:00",
                "mobile": "9876543210",
                "name": "ISO Visitor",
                "to_meet": "Host A",
                "department": "CSE",
            },
            {
                "id": "v2",
                "date": "14-12-2026",
                "in_time": "10:15:00",
                "mobile": "9876543211",
                "name": "DMY Visitor",
                "to_meet": "Host B",
                "department": "IT",
            },
            {
                "id": "v3",
                "date": "2026-12-01",
                "in_time": "11:00:00",
                "mobile": "9876543212",
                "name": "Old Visitor",
                "to_meet": "Host C",
                "department": "ECE",
            },
        ]

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            response = client.post(
                "/api/admin/filter_data",
                json={"from": "2026-12-14", "to": "2026-12-14"},
            )

        self.assertEqual(response.status_code, 200)
        rows = response.get_json()["data"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([row[3] for row in rows], ["DMY Visitor", "ISO Visitor"])

    def test_book_visitor_uses_session_dept_and_admin_defaults(self):
        client = app_module.app.test_client()
        fake_store = Mock()
        fake_store.get_records.return_value = []
        fake_store.locked.return_value = nullcontext()

        with client.session_transaction() as session:
            session["role"] = "Faculty"
            session["user"] = "faculty@sritcbe.ac.in"
            session["name"] = "Prof. A"
            session["dept"] = "AI&DS"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            resp = client.post(
                "/api/book_visitor",
                json={"mobile": "9876543210", "name": "Guest", "purpose": "Meeting"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            fake_store.append_record.call_args.args[1]["host_department"], "AI&DS"
        )

        with client.session_transaction() as session:
            session["role"] = "Admin"
            session["user"] = "admin@sritcbe.ac.in"
            session["name"] = "Admin User"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            resp = client.post(
                "/api/book_visitor",
                json={
                    "mobile": "9876543211",
                    "name": "Guest 2",
                    "purpose": "Meeting",
                    "to_meet": "",
                    "department": "",
                },
            )
        self.assertEqual(resp.status_code, 200)
        admin_rec = fake_store.append_record.call_args.args[1]
        self.assertEqual(admin_rec["host_name"], "Admin User")
        self.assertEqual(admin_rec["host_department"], "ADMIN")

    def test_admin_dashboard_overview_and_filtered_tables_include_photo_column(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["user"] = "admin@sritcbe.ac.in"
            session["role"] = "Admin"
        store = Mock()
        store.get_records.return_value = [
            {
                "id": "v1",
                "date": "2026-12-14",
                "in_time": "09:00:00",
                "name": "Visitor One",
                "to_meet": "Host",
                "department": "CSE",
                "photo_file_id": "drive-123",
                "created_at": "2026-12-14T09:00:00",
            }
        ]
        with patch.object(app_module, "get_sheets_store", return_value=store):
            response = client.get("/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'href="/api/photo/v1"', response.data)
        self.assertEqual(response.data.count(b"</body>"), 1)

    def test_health_endpoint_reports_non_sensitive_component_status(self):
        client = app_module.app.test_client()
        fake_store = Mock()
        fake_store.get_records.return_value = [{"email": "a@b.com", "role": "Faculty"}]
        env = {
            "FIREBASE_API_KEY": "k",
            "FIREBASE_AUTH_DOMAIN": "d",
            "FIREBASE_PROJECT_ID": "p",
            "FIREBASE_APP_ID": "a",
        }
        with patch.dict(os.environ, env):
            with patch.object(app_module, "_firebase_admin_auth", return_value=Mock()):
                with patch.object(app_module, "get_sheets_store", return_value=fake_store):
                    resp = client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["status"], "ok")

        with patch.dict(os.environ, env):
            with patch.object(
                app_module,
                "_firebase_admin_auth",
                side_effect=app_module.FirebaseConfigurationError("missing"),
            ):
                with patch.object(
                    app_module,
                    "get_sheets_store",
                    side_effect=SheetsConfigurationError("missing"),
                ):
                    resp = client.get("/api/health")
        self.assertEqual(resp.status_code, 503)
        body = resp.get_json()
        self.assertEqual(body["status"], "degraded")
        self.assertEqual(body["errors"]["firebase_admin"], "FirebaseConfigurationError")
        self.assertEqual(body["errors"]["access_sheet"], "SheetsConfigurationError")

    def test_json_credentials_handle_quoted_and_multiline_pasted_json(self):
        import json as _json
        store = SheetsStore()
        client = Mock()
        raw_multiline = (
            '\'{"type": "service_account", "project_id": "p1",\n'
            '"private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",\n'
            '"client_email": "svc@p1.iam.gserviceaccount.com"}\''
        )
        with patch.dict(
            os.environ,
            {
                "GOOGLE_SERVICE_ACCOUNT_JSON": raw_multiline,
                "GOOGLE_ACCESS_SHEET_ID": "access-id",
            },
            clear=False,
        ):
            with patch(
                "sheets_store.gspread.service_account_from_dict", return_value=client
            ) as from_dict:
                store._open_spreadsheet("Access")
        self.assertEqual(from_dict.call_args.args[0]["project_id"], "p1")


class DashboardEnhancementTests(unittest.TestCase):
    def test_faculty_bookings_returns_only_own_bookings_and_summary(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Faculty"
            session["user"] = "fac1@sritcbe.ac.in"

        fake_store = Mock()
        fake_store.get_records.return_value = [
            {
                "id": "b1",
                "booking_time": "2026-12-14T10:00:00+05:30",
                "booked_by_email": "fac1@sritcbe.ac.in",
                "visitor_name": "Guest 1",
                "visitor_mobile": "9876543210",
                "purpose": "Meeting",
                "status": "Pending",
            },
            {
                "id": "b2",
                "booking_time": "2026-12-13T09:00:00+05:30",
                "booked_by_email": "fac1@sritcbe.ac.in",
                "visitor_name": "Guest 2",
                "visitor_mobile": "9876543211",
                "purpose": "Lecture",
                "status": "Arrived",
            },
            {
                "id": "b3",
                "booking_time": "2026-12-14T11:00:00+05:30",
                "booked_by_email": "other@sritcbe.ac.in",
                "visitor_name": "Other Guest",
                "visitor_mobile": "9999999999",
                "purpose": "Other",
                "status": "Pending",
            },
        ]
        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            resp = client.get("/api/faculty/bookings")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["summary"], {"pending": 1, "arrived": 1, "cancelled": 0, "total": 2})
        self.assertEqual([b["id"] for b in body["bookings"]], ["b1", "b2"])

    def test_faculty_can_cancel_own_pending_booking_but_not_others(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Faculty"
            session["user"] = "fac1@sritcbe.ac.in"

        fake_store = Mock()
        fake_store.locked.return_value = nullcontext()
        fake_store.update_record.return_value = True
        fake_store.get_records.return_value = [
            {
                "id": "b-own",
                "booked_by_email": "fac1@sritcbe.ac.in",
                "status": "Pending",
            },
            {
                "id": "b-other",
                "booked_by_email": "other@sritcbe.ac.in",
                "status": "Pending",
            },
        ]
        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            ok_resp = client.post("/api/bookings/cancel", json={"booking_id": "b-own"})
            deny_resp = client.post("/api/bookings/cancel", json={"booking_id": "b-other"})

        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(
            fake_store.update_record.call_args.args[3]["status"],
            "Cancelled",
        )
        self.assertEqual(deny_resp.status_code, 403)

    def test_admin_can_checkout_visitor_and_filter_with_department_and_status(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Admin"
            session["user"] = "admin@sritcbe.ac.in"

        fake_store = Mock()
        fake_store.locked.return_value = nullcontext()
        fake_store.update_record.return_value = True
        fake_store.get_records.return_value = [
            {
                "id": "v-prev",
                "date": "2026-12-13",
                "in_time": "10:00:00",
                "mobile": "9876543210",
                "name": "Prev Visitor",
                "designation": "Parent",
                "department": "CSE",
                "to_meet": "Prof A",
                "out_time": "",
            },
            {
                "id": "v-out",
                "date": "2026-12-13",
                "in_time": "11:00:00",
                "mobile": "9876543211",
                "name": "Out Visitor",
                "designation": "Vendor",
                "department": "IT",
                "to_meet": "Prof B",
                "out_time": "12:00:00",
            },
        ]

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            checkout_resp = client.post(
                "/api/checkout_visitor",
                json={"visitor_id": "v-prev", "custom_time": "17:30"},
            )
            filter_resp = client.post(
                "/api/admin/filter_data",
                json={
                    "from": "2026-12-13",
                    "to": "2026-12-13",
                    "department": "CSE",
                    "status": "inside",
                },
            )

        self.assertEqual(checkout_resp.status_code, 200)
        self.assertEqual(checkout_resp.get_json()["out_time"], "05:30 PM")
        self.assertEqual(filter_resp.status_code, 200)
        body = filter_resp.get_json()
        self.assertEqual(len(body["data"]), 1)
        self.assertEqual(body["data"][0][3], "Prev Visitor")
        self.assertEqual(body["summary"]["inside"], 1)

    def test_security_stats_returns_live_counts(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Security"
            session["user"] = "sec@sritcbe.ac.in"

        today_iso = app_module.datetime.now(app_module.IST).date().isoformat()
        fake_store = Mock()
        fake_store.get_records.side_effect = [
            [
                {"id": "v1", "date": today_iso, "out_time": ""},
                {"id": "v2", "date": "2026-12-01", "out_time": ""},
            ],
            [
                {"id": "b1", "status": "Pending"},
                {"id": "b2", "status": "Arrived"},
            ],
        ]
        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            resp = client.get("/api/security/stats")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {
            "status": "success",
            "pending_bookings": 1,
            "active_visitors": 2,
            "today_entries": 1,
        })

    def test_faculty_and_admin_dashboards_render_new_sections(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Faculty"
            session["user"] = "fac@sritcbe.ac.in"
            session["name"] = "Faculty One"
            session["dept"] = "CSE"
        fac_resp = client.get("/dashboard")
        self.assertEqual(fac_resp.status_code, 200)
        self.assertIn(b"My Bookings", fac_resp.data)
        self.assertIn(b"Book Again", fac_resp.data)

        with client.session_transaction() as session:
            session["role"] = "Admin"
            session["user"] = "admin@sritcbe.ac.in"
            session["name"] = "Admin One"
        store = Mock()
        store.get_records.return_value = []
        with patch.object(app_module, "get_sheets_store", return_value=store):
            adm_resp = client.get("/dashboard")
        self.assertEqual(adm_resp.status_code, 200)
        self.assertIn(b"Campus Analytics", adm_resp.data)
        self.assertIn(b"Previous-Day Open", adm_resp.data)
        self.assertIn(b"Access List", adm_resp.data)


class DrivePhotoStorageTests(unittest.TestCase):
    def test_visitor_entry_uploads_photo_and_stores_drive_reference(self):
        image = b"\xff\xd8\xfftest-image"
        image_data = "data:image/jpeg;base64," + app_module.base64.b64encode(image).decode()
        fake_store = Mock()
        fake_store.get_records.return_value = []
        fake_store.locked.return_value = nullcontext()
        fake_drive = Mock()
        fake_drive.upload_photo.return_value = ("private-drive-file-id", 1)
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Security"
            session["user"] = "security@sritcbe.ac.in"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            with patch.object(app_module, "get_drive_store", return_value=fake_drive):
                response = client.post(
                    "/api/entry",
                    json={
                        "mobile": "9876543210",
                        "name": "Visitor",
                        "to_meet": "Faculty",
                        "department": "CSE",
                        "image": image_data,
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "success")
        upload_args = fake_drive.upload_photo.call_args.args
        self.assertEqual(upload_args[:2], (image, "image/jpeg"))
        self.assertRegex(upload_args[2], r"^\d{2}-\d{2}-\d{4}$")
        record = fake_store.append_record.call_args.args[1]
        self.assertEqual(record["photo_file_id"], "")
        self.assertEqual(record["photo_url"], "")
        self.assertNotIn("photo_data", record)
        photo_updates = fake_store.update_record.call_args.args[3]
        self.assertEqual(photo_updates["photo_file_id"], "private-drive-file-id")
        self.assertEqual(photo_updates["photo_mime_type"], "image/jpeg")
        self.assertEqual(photo_updates["photo_number"], 1)
        self.assertEqual(photo_updates["photo_folder_name"], upload_args[2])

    def test_visitor_entry_is_saved_without_a_photo(self):
        fake_store = Mock()
        fake_store.get_records.return_value = []
        fake_store.locked.return_value = nullcontext()
        fake_drive = Mock()
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Security"
            session["user"] = "security@sritcbe.ac.in"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            with patch.object(app_module, "get_drive_store", return_value=fake_drive):
                response = client.post(
                    "/api/entry",
                    json={
                        "mobile": "9876543210",
                        "name": "Visitor",
                        "to_meet": "Faculty",
                        "department": "CSE",
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "success")
        fake_store.append_record.assert_called_once()
        fake_drive.upload_photo.assert_not_called()

    def test_visitor_entry_is_saved_when_photo_upload_fails(self):
        image = b"\xff\xd8\xfftest-image"
        image_data = (
            "data:image/jpeg;base64,"
            + app_module.base64.b64encode(image).decode()
        )
        fake_store = Mock()
        fake_store.get_records.return_value = []
        fake_store.locked.return_value = nullcontext()
        fake_drive = Mock()
        fake_drive.upload_photo.side_effect = DriveConfigurationError(
            "Google service accounts do not have Drive storage quota."
        )
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Security"
            session["user"] = "security@sritcbe.ac.in"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            with patch.object(app_module, "get_drive_store", return_value=fake_drive):
                response = client.post(
                    "/api/entry",
                    json={
                        "mobile": "9876543210",
                        "name": "Visitor",
                        "to_meet": "Faculty",
                        "department": "CSE",
                        "image": image_data,
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "success")
        self.assertIn("storage quota", response.get_json()["warning"])
        fake_store.append_record.assert_called_once()

    def test_visitor_entry_returns_sheet_error_when_record_cannot_be_saved(self):
        fake_store = Mock()
        fake_store.locked.return_value = nullcontext()
        fake_store.append_record.side_effect = SheetsConfigurationError(
            "Visitors worksheet schema mismatch."
        )
        fake_drive = Mock()
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Security"
            session["user"] = "security@sritcbe.ac.in"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            with patch.object(app_module, "get_drive_store", return_value=fake_drive):
                response = client.post(
                    "/api/entry",
                    json={
                        "mobile": "9876543210",
                        "name": "Visitor",
                        "to_meet": "Faculty",
                        "department": "CSE",
                    },
                )

        self.assertEqual(response.status_code, 503)
        self.assertIn("Google Sheets", response.get_json()["message"])
        fake_drive.upload_photo.assert_not_called()

    def test_photo_endpoint_requires_staff_role_and_serves_private_drive_image(self):
        client = app_module.app.test_client()
        with client.session_transaction() as session:
            session["role"] = "Faculty"
        response = client.get("/api/photo/visitor-1")
        self.assertEqual(response.status_code, 403)

        fake_store = Mock()
        fake_store.get_records.return_value = [
            {
                "id": "visitor-1",
                "photo_file_id": "private-drive-file-id",
                "photo_mime_type": "image/png",
            }
        ]
        fake_drive = Mock()
        fake_drive.download_photo.return_value = b"\x89PNG\r\n\x1a\nimage"
        with client.session_transaction() as session:
            session["role"] = "Security"

        with patch.object(app_module, "get_sheets_store", return_value=fake_store):
            with patch.object(app_module, "get_drive_store", return_value=fake_drive):
                response = client.get("/api/photo/visitor-1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertEqual(response.data, fake_drive.download_photo.return_value)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")


class SheetsStoreTests(unittest.TestCase):
    def test_access_sheet_headers_are_mapped_to_canonical_fields(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            ["Email", "Role", "Name", "Dept"],
            ["security@sritcbe.ac.in", "Security", "Security User", "CSE"],
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)

        self.assertEqual(
            store.get_records("Access"),
            [{
                "email": "security@sritcbe.ac.in",
                "role": "Security",
                "name": "Security User",
                "department": "CSE",
            }],
        )

    def test_access_sheet_requires_only_email_and_role_headers(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            ["Email", "Role"],
            ["faculty.cse@sritcbe.ac.in", "Faculty"],
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)

        self.assertEqual(
            store.get_records("Access"),
            [{
                "email": "faculty.cse@sritcbe.ac.in",
                "role": "Faculty",
            }],
        )

    def test_read_requires_expected_columns(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [["id", "name"]]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)

        with self.assertRaises(SheetsConfigurationError):
            store.get_records("Visitors")

    def test_requested_visitor_headers_map_to_app_fields(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            [
                "id", "date", "in time", "mobile", "name", "designation",
                "company", "laptop", "tomeet", "dept", "photoURL", "out time",
                "Security id", "Vehicle number", "created_at",
                "photo_mime_type", "photo_number", "photo_folder_name",
            ],
            [
                "visitor-1", "2026-12-13", "10:00", "9876543210", "Visitor",
                "Guest", "Company", "-", "Host", "CSE", "private-drive-id",
                "", "security@sritcbe.ac.in", "TN01", "2026-12-13T10:00:00",
                "image/jpeg", "1", "13-12-2026",
            ],
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)

        record = store.get_records("Visitors")[0]

        self.assertEqual(record["in_time"], "10:00")
        self.assertEqual(record["to_meet"], "Host")
        self.assertEqual(record["department"], "CSE")
        self.assertEqual(record["photo_file_id"], "private-drive-id")
        self.assertEqual(record["entered_by"], "security@sritcbe.ac.in")
        self.assertEqual(record["vehicle_number"], "TN01")

    def test_visitor_entry_writes_to_requested_sheet_headers(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.row_values.return_value = [
            "id", "date", "in time", "mobile", "name", "designation",
            "company", "laptop", "tomeet", "dept", "photoURL", "out time",
            "Security id", "Vehicle number", "created_at",
            "photo_mime_type", "photo_number", "photo_folder_name",
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)
        record = {
            "id": "visitor-1",
            "date": "2026-12-13",
            "in_time": "10:00",
            "mobile": "9876543210",
            "name": "Visitor",
            "designation": "Guest",
            "company": "Company",
            "laptop": "-",
            "to_meet": "Host",
            "department": "CSE",
            "photo_url": "/api/photo/visitor-1",
            "out_time": "",
            "entered_by": "security@sritcbe.ac.in",
            "vehicle_number": "TN01",
            "created_at": "2026-12-13T10:00:00",
            "photo_file_id": "private-drive-id",
            "photo_mime_type": "image/jpeg",
            "photo_number": 1,
            "photo_folder_name": "13-12-2026",
        }

        store.append_record("Visitors", record)

        written_values = worksheet.append_row.call_args.args[0]
        self.assertEqual(written_values[2], "10:00")
        self.assertEqual(written_values[8], "Host")
        self.assertEqual(written_values[9], "CSE")
        self.assertEqual(written_values[10], "private-drive-id")
        self.assertEqual(written_values[12], "security@sritcbe.ac.in")
        self.assertEqual(written_values[13], "TN01")

    def test_requested_booking_headers_map_to_app_fields(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            [
                "id", "time", "faculty email", "faculty name", "department",
                "mobile", "name", "purpose", "status", "company",
                "vehicle number", "created_at", "updated_at",
            ],
            [
                "booking-1", "2026-12-13T10:00:00",
                "faculty@sritcbe.ac.in", "Faculty Name", "CSE",
                "9876543210", "Visitor", "Meeting", "Pending", "Company",
                "TN01", "2026-12-13T10:00:00", "2026-12-13T10:00:00",
            ],
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)

        record = store.get_records("Bookings")[0]

        self.assertEqual(record["booking_time"], "2026-12-13T10:00:00")
        self.assertEqual(record["booked_by_email"], "faculty@sritcbe.ac.in")
        self.assertEqual(record["host_name"], "Faculty Name")
        self.assertEqual(record["host_department"], "CSE")
        self.assertEqual(record["visitor_mobile"], "9876543210")
        self.assertEqual(record["visitor_name"], "Visitor")

    def test_updates_existing_record_without_losing_other_cells(self):
        store = SheetsStore()
        worksheet = Mock()
        worksheet.get_all_values.return_value = [
            ["id", "status", "name"],
            ["42", "Pending", "Visitor"],
        ]
        spreadsheet = Mock()
        spreadsheet.worksheet.return_value = worksheet
        store._open_spreadsheet = Mock(return_value=spreadsheet)

        self.assertTrue(store.update_record("Bookings", "id", 42, {"status": "Arrived"}))
        worksheet.update.assert_called_once_with(
            "A2:C2",
            [["42", "Arrived", "Visitor"]],
            value_input_option="RAW",
        )

    def test_access_and_operational_workbooks_use_separate_ids(self):
        store = SheetsStore()
        client = Mock()
        client.open_by_key.side_effect = ["access-id", "data-id"]
        with patch.dict(os.environ, {
            "GOOGLE_SERVICE_ACCOUNT_FILE": __file__,
            "GOOGLE_ACCESS_SHEET_ID": "access-id",
            "GOOGLE_DATA_SHEET_ID": "data-id",
        }):
            with patch("sheets_store.gspread.service_account", return_value=client):
                store._open_spreadsheet("Access")
                store._open_spreadsheet("Visitors")

        self.assertEqual(client.open_by_key.call_args_list[0].args, ("access-id",))
        self.assertEqual(client.open_by_key.call_args_list[1].args, ("data-id",))

    def test_spreadsheet_permission_error_becomes_configuration_error(self):
        store = SheetsStore()
        store._client = Mock()
        store._client.open_by_key.side_effect = PermissionError

        with patch.dict(os.environ, {
            "GOOGLE_SERVICE_ACCOUNT_FILE": __file__,
            "GOOGLE_ACCESS_SHEET_ID": "access-id",
        }):
            with self.assertRaisesRegex(
                SheetsConfigurationError, "cannot access the configured 'Access' spreadsheet"
            ):
                store._open_spreadsheet("Access")


class DriveStoreTests(unittest.TestCase):
    def test_photo_upload_uses_daily_folder_and_next_numbered_filename(self):
        store = DriveStore()
        service = Mock()
        service.files.return_value.create.return_value.execute.return_value = {
            "id": "drive-file-id"
        }
        store._get_service = Mock(return_value=service)
        store._get_shared_drive_id = Mock(return_value="shared-drive-id")
        store._get_or_create_daily_folder = Mock(return_value="daily-folder-id")
        store._next_photo_number = Mock(return_value=4)

        with patch.dict(os.environ, {"GOOGLE_DRIVE_ROOT_FOLDER_ID": "RootFolder_1"}):
            result = store.upload_photo(
                b"\xff\xd8\xffimage", "image/jpeg", "12-02-2026"
            )

        self.assertEqual(result, ("drive-file-id", 4))
        create_call = service.files.return_value.create.call_args.kwargs
        self.assertEqual(create_call["body"]["name"], "4.jpg")
        self.assertEqual(create_call["body"]["parents"], ["daily-folder-id"])
        self.assertTrue(create_call["supportsAllDrives"])
        store._get_or_create_daily_folder.assert_called_once_with(
            service, "RootFolder_1", "12-02-2026", "shared-drive-id"
        )
        store._next_photo_number.assert_called_once_with(
            service, "daily-folder-id", "shared-drive-id"
        )

    def test_my_drive_root_returns_shared_drive_requirement(self):
        store = DriveStore()
        service = Mock()
        service.files.return_value.get.return_value.execute.return_value = {
            "id": "my-drive-folder",
            "mimeType": "application/vnd.google-apps.folder",
        }

        with self.assertRaisesRegex(
            DriveConfigurationError, "Google Workspace Shared Drive"
        ):
            store._get_shared_drive_id(service, "my-drive-folder")

    def test_shared_drive_folder_lookup_uses_shared_drive_api_parameters(self):
        params = DriveStore._shared_drive_list_params("shared-drive-id")

        self.assertEqual(params["corpora"], "drive")
        self.assertEqual(params["driveId"], "shared-drive-id")
        self.assertTrue(params["includeItemsFromAllDrives"])
        self.assertTrue(params["supportsAllDrives"])

    def test_next_photo_number_uses_highest_existing_daily_number(self):
        store = DriveStore()
        service = Mock()
        service.files.return_value.list.return_value.execute.return_value = {
            "files": [
                {"name": "1.jpg", "mimeType": "image/jpeg"},
                {"name": "3.png", "mimeType": "image/png"},
                {
                    "name": "4",
                    "mimeType": "application/vnd.google-apps.folder",
                },
                {"name": "old-photo.jpg", "mimeType": "image/jpeg"},
            ]
        }

        self.assertEqual(store._next_photo_number(service, "daily-folder-id"), 4)

    def test_daily_folder_is_created_under_configured_root_when_missing(self):
        store = DriveStore()
        service = Mock()
        service.files.return_value.list.return_value.execute.return_value = {
            "files": []
        }
        service.files.return_value.create.return_value.execute.return_value = {
            "id": "new-daily-folder"
        }

        folder_id = store._get_or_create_daily_folder(
            service, "root-folder", "12-02-2026", "shared-drive-id"
        )

        self.assertEqual(folder_id, "new-daily-folder")
        list_call = service.files.return_value.list.call_args.kwargs
        self.assertEqual(list_call["corpora"], "drive")
        self.assertEqual(list_call["driveId"], "shared-drive-id")
        self.assertTrue(list_call["supportsAllDrives"])
        self.assertTrue(list_call["includeItemsFromAllDrives"])
        create_call = service.files.return_value.create.call_args.kwargs
        self.assertEqual(create_call["body"]["name"], "12-02-2026")
        self.assertEqual(create_call["body"]["parents"], ["root-folder"])
        self.assertTrue(create_call["supportsAllDrives"])


if __name__ == "__main__":
    unittest.main()
