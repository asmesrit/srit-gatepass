"""The whole app against a pretend Firebase. Run with: python run_local.py test"""
import base64
import json
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime as real_datetime
from unittest.mock import patch

import helpers  # noqa: F401  must come before app

import app as gate
from store import get_store

JPEG = b"\xff\xd8\xff" + b"0" * 5000
PHOTO = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
DAY = "2027-01-04"


def at(clock_text, day=DAY):
    """Makes the app believe it is this time in India."""
    moment = gate.IST.localize(real_datetime.fromisoformat(f"{day}T{clock_text}"))

    class Clock(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    return patch.object(gate, "datetime", Clock)


class GatePassTest(unittest.TestCase):
    def setUp(self):
        helpers.empty_database()
        gate._staff_cache.clear()
        self.store = get_store()
        helpers.add_staff(self.store)
        clock = at("10:00:00")
        clock.start()
        self.addCleanup(patch.stopall)

    def sign_in(self, who):
        email = who if "@" in who else f"{who}@gatepass.test"
        client = gate.app.test_client()
        reply = client.post("/api/login", json={"idToken": helpers.google_token(email)})
        self.assertEqual(reply.status_code, 200, reply.get_data(as_text=True))
        return client

    def book(self, client, mobile="9876543210", day=DAY, **more):
        return client.post("/api/book_visitor", json={
            "name": "Ravi Kumar", "mobile": mobile, "purpose": "Meeting", "visit_date": day, **more})

    def enter(self, client, mobile="9876543210", **more):
        return client.post("/api/entry", json={
            "name": "Ravi Kumar", "mobile": mobile, "to_meet": "Farida Faculty",
            "department": "CSE", "purpose": "Meeting", **more})


class SigningIn(GatePassTest):
    def test_strangers_are_refused(self):
        reply = gate.app.test_client().post(
            "/api/login", json={"idToken": helpers.google_token("someone@example.com")})
        self.assertEqual(reply.status_code, 403)
        self.assertIn("staff list", reply.get_json()["message"])

    def test_unverified_email_is_refused(self):
        with patch.object(gate, "_firebase_admin_auth") as auth:
            auth.return_value.verify_id_token.return_value = {
                "email": "admin@gatepass.test", "email_verified": False}
            reply = gate.app.test_client().post("/api/login", json={"idToken": "x"})
        self.assertEqual(reply.status_code, 403)

    def test_a_made_up_token_is_refused(self):
        reply = gate.app.test_client().post("/api/login", json={"idToken": "made-up"})
        self.assertEqual(reply.status_code, 401)

    def test_everyone_gets_their_own_screen(self):
        for who, title in (("admin", "Admin Console"), ("principal", "Principal | SRIT"),
                           ("faculty.cse", "Faculty Portal"), ("security", "Main Gate")):
            page = self.sign_in(who).get("/dashboard")
            self.assertEqual(page.status_code, 200)
            self.assertIn(title, page.get_data(as_text=True))

    def test_signed_out_people_see_nothing(self):
        client = gate.app.test_client()
        self.assertEqual(client.get("/dashboard").status_code, 302)
        for path in ("/api/get_active_visitors", "/api/get_today_bookings", "/api/faculty/bookings",
                     "/api/security/stats", "/api/check_visitor?mobile=9876543210",
                     "/api/admin/download_report", "/api/analytics/month", "/api/photo/x"):
            self.assertEqual(client.get(path).status_code, 403, path)

    def test_the_database_is_closed_to_everyone_else(self):
        import os
        import urllib.error
        import urllib.request
        url = "http://{}/v1/projects/{}/databases/(default)/documents/staff".format(
            os.environ["FIRESTORE_EMULATOR_HOST"], helpers.PROJECT)
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(url, timeout=20)
        self.assertEqual(refused.exception.code, 403)


class ManagingStaff(GatePassTest):
    def test_admin_adds_changes_and_removes(self):
        admin = self.sign_in("admin")
        person = {"email": " New.Person@Example.com ", "name": "New Person", "role": "Security"}
        self.assertTrue(admin.post("/api/admin/staff", json=person).get_json()["added"])
        newcomer = self.sign_in("new.person@example.com")
        self.assertEqual(newcomer.get("/api/security/stats").status_code, 200)

        admin.post("/api/admin/staff", json=dict(person, role="Faculty"))
        self.assertEqual(newcomer.get("/api/security/stats").status_code, 403)
        self.assertEqual(newcomer.get("/api/faculty/bookings").status_code, 200)

        admin.post("/api/admin/staff/remove", json={"email": "new.person@example.com"})
        self.assertEqual(newcomer.get("/api/faculty/bookings").status_code, 401)
        self.assertEqual(newcomer.get("/dashboard").status_code, 302)

    def test_removal_reaches_other_servers_within_a_minute(self):
        client = self.sign_in("security")
        self.store.remove_staff("security@gatepass.test")
        self.assertEqual(client.get("/api/security/stats").status_code, 200)
        saved_at, record = gate._staff_cache["security@gatepass.test"]
        gate._staff_cache["security@gatepass.test"] = (saved_at - 61, record)
        self.assertEqual(client.get("/api/security/stats").status_code, 401)

    def test_only_the_admin_manages_staff(self):
        for who in ("principal", "faculty.cse", "security"):
            client = self.sign_in(who)
            self.assertEqual(client.post("/api/admin/staff", json={}).status_code, 403)
            self.assertEqual(client.post("/api/admin/staff/remove", json={}).status_code, 403)

    def test_the_last_admin_stays(self):
        admin = self.sign_in("admin")
        me = "admin@gatepass.test"
        self.assertEqual(admin.post("/api/admin/staff/remove", json={"email": me}).status_code, 400)
        self.assertEqual(admin.post("/api/admin/staff", json={
            "email": me, "name": "A", "role": "Faculty"}).status_code, 400)
        from store import LastAdmin
        with self.assertRaises(LastAdmin):
            self.store.remove_staff(me)

    def test_two_admins_cannot_remove_each_other(self):
        self.store.save_staff({"email": "second@gatepass.test", "name": "B", "role": "Admin"})
        from store import LastAdmin

        def remove(email):
            try:
                self.store.remove_staff(email)
            except LastAdmin:
                pass
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(remove, ["admin@gatepass.test", "second@gatepass.test"]))
        self.assertEqual(sum(p["role"] == "Admin" for p in self.store.list_staff()), 1)

    def test_wrong_details_are_refused(self):
        admin = self.sign_in("admin")
        good = {"email": "a@b.co", "name": "A", "role": "Faculty"}
        for bad in ({"email": "not-an-email"}, {"email": "a/b@c.co"}, {"name": " "}, {"role": "Student"}):
            self.assertEqual(admin.post("/api/admin/staff", json=dict(good, **bad)).status_code, 400, bad)


class NoStudents(GatePassTest):
    STUDENTS = ("student.9900123", "student.900123", "9900123.student", "23cs001.student", "student.lecse", "Student.LEIT")
    STAFF = ("kumar.it", "kumar.cse", "kumar", "lena.mech", "kumar2.it", "lee.ece", "kumar.lead",
             "campusconnect", "principal2026")

    def test_telling_students_from_staff(self):
        for name in self.STUDENTS:
            self.assertTrue(gate.is_student_email(name + "@sritcbe.ac.in"), name)
        for name in self.STAFF:
            self.assertFalse(gate.is_student_email(name + "@sritcbe.ac.in"), name)
        self.assertFalse(gate.is_student_email("kumar123456@example.com"))

    def test_admin_cannot_add_a_student(self):
        reply = self.sign_in("admin").post("/api/admin/staff", json={
            "email": "Student.9900123@sritcbe.ac.in", "name": "Student", "role": "Security"})
        self.assertEqual(reply.status_code, 400)
        self.assertIn("student", reply.get_json()["message"])

    def test_a_student_already_on_the_list_is_refused(self):
        email = "student.9900123@sritcbe.ac.in"
        self.store.save_staff({"email": email, "name": "Student", "role": "Security"})
        reply = gate.app.test_client().post("/api/login", json={"idToken": helpers.google_token(email)})
        self.assertEqual(reply.status_code, 403)
        self.assertIn("student", reply.get_json()["message"])
        with patch.object(gate, "is_student_email", return_value=False):
            client = self.sign_in(email)
        self.assertEqual(client.get("/api/security/stats").status_code, 401)
        page = self.sign_in("admin").get("/dashboard").get_data(as_text=True)
        self.assertIn("Student email: blocked", page)


    def test_the_admin_can_allow_one_student(self):
        admin, email = self.sign_in("admin"), "student.9900123@sritcbe.ac.in"
        person = {"email": email, "name": "Student", "role": "Security"}
        self.assertEqual(admin.post("/api/admin/staff", json=dict(person, student_allowed="yes")).status_code, 400)
        self.assertEqual(admin.post("/api/admin/staff", json=dict(person, student_allowed=True)).status_code, 200)
        client = self.sign_in(email)
        self.assertEqual(client.get("/api/security/stats").status_code, 200)
        self.assertIn("Student email: allowed", admin.get("/dashboard").get_data(as_text=True))
        admin.post("/api/admin/staff/remove", json={"email": email})
        self.assertEqual(client.get("/api/security/stats").status_code, 401)


class ThePrincipal(GatePassTest):
    def test_sees_everything_and_changes_nothing(self):
        security, principal = self.sign_in("security"), self.sign_in("principal")
        visit = self.enter(security, image=PHOTO).get_json()["pass_id"]
        page = principal.get("/dashboard").get_data(as_text=True)
        self.assertIn("Ravi Kumar", page)
        self.assertNotIn('id="staff-form"', page)
        self.assertNotIn("security@gatepass.test</td>", page)
        self.assertNotIn('data-entry="', page)
        self.assertEqual(principal.get(f"/api/photo/{visit}").status_code, 200)
        self.assertEqual(principal.get("/api/analytics/month").get_json()["data"]["total"], 1)
        self.assertEqual(len(principal.post("/api/admin/filter_data", json={
            "from": DAY, "to": DAY}).get_json()["data"]), 1)
        self.assertEqual(principal.post("/api/checkout_visitor", json={"visitor_id": visit}).status_code, 403)
        self.assertEqual(self.enter(principal).status_code, 403)

    def test_books_visitors_and_cancels_only_their_own(self):
        principal, faculty = self.sign_in("principal"), self.sign_in("faculty.cse")
        self.assertEqual(self.book(principal).status_code, 200)
        self.assertEqual(self.book(faculty, "9000000001").status_code, 200)
        mine, theirs = sorted(self.store.recent_bookings(), key=lambda b: b["visitor_mobile"], reverse=True)
        self.assertEqual((mine["host_name"], mine["host_department"]), ("Prakash Principal", "PRINCIPAL"))
        cancel = lambda b: principal.post("/api/bookings/cancel", json={"booking_id": b["id"]}).status_code
        self.assertEqual((cancel(theirs), cancel(mine)), (403, 200))


class Bookings(GatePassTest):
    def test_one_booking_per_visitor_per_day(self):
        faculty, other = self.sign_in("faculty.cse"), self.sign_in("faculty.it")
        self.assertEqual(self.book(faculty).status_code, 200)
        self.assertEqual(self.book(other, "+91 98765 43210").status_code, 409)
        self.assertEqual(self.book(faculty, day="2027-01-05").status_code, 200)

    def test_two_people_booking_at_once(self):
        clients = [self.sign_in("faculty.cse"), self.sign_in("faculty.it")] * 3
        with ThreadPoolExecutor(6) as pool:
            codes = sorted(pool.map(lambda c: self.book(c).status_code, clients))
        self.assertEqual(codes.count(200), 1, codes)
        self.assertEqual(len(self.store.recent_bookings()), 1)

    def test_visit_dates(self):
        faculty = self.sign_in("faculty.cse")
        for day, code in (("2027-01-03", 400), ("", 400), ("2027-05-30", 400), ("2027-04-04", 200)):
            self.assertEqual(self.book(faculty, day=day).status_code, code, day)
        with at("16:54:59"):
            self.assertEqual(self.book(faculty, "9000000001").status_code, 200)
        with at("16:55:00"):
            self.assertEqual(self.book(faculty, "9000000002").status_code, 400)
            self.assertEqual(self.book(faculty, "9000000002", "2027-01-05").status_code, 200)
            self.assertIn('value="2027-01-05" min="2027-01-05"', faculty.get("/dashboard").get_data(as_text=True))

    def test_unused_bookings_close_at_4_55(self):
        faculty, security = self.sign_in("faculty.cse"), self.sign_in("security")
        self.book(faculty)
        self.book(faculty, "9000000001", "2027-01-05")
        with at("16:54:59"):
            self.assertEqual(len(security.get("/api/get_today_bookings").get_json()), 2)
        with at("16:55:00"):
            # The faculty member sees it even before anything else has looked.
            self.assertEqual(faculty.get("/api/faculty/bookings").get_json()["summary"]["closed"], 1)
            left = security.get("/api/get_today_bookings").get_json()
        self.assertEqual([b["visitor_mobile"] for b in left], ["9000000001"])
        self.assertEqual(sorted(b["status"] for b in self.store.recent_bookings()), ["Closed", "Pending"])

    def test_faculty_see_and_cancel_only_their_own(self):
        mine, other = self.sign_in("faculty.cse"), self.sign_in("faculty.it")
        self.book(mine)
        booking = mine.get("/api/faculty/bookings").get_json()["bookings"][0]
        self.assertEqual(other.get("/api/faculty/bookings").get_json()["bookings"], [])
        cancel = lambda c: c.post("/api/bookings/cancel", json={"booking_id": booking["id"]}).status_code
        self.assertEqual((cancel(other), cancel(mine), cancel(mine)), (403, 200, 400))

    def test_wrong_details_are_refused(self):
        faculty = self.sign_in("faculty.cse")
        for mobile in ("", "12345", "abcdefghij", "98765432101"):
            self.assertEqual(self.book(faculty, mobile).status_code, 400, mobile)
        self.assertEqual(self.book(faculty, name="").status_code, 400)
        self.assertEqual(self.book(faculty, "09876543210").status_code, 200)
        self.assertEqual(self.store.recent_bookings()[0]["visitor_mobile"], "9876543210")

    def test_faculty_do_not_learn_who_a_visitor_met(self):
        self.enter(self.sign_in("security"))
        found = self.sign_in("faculty.it").get("/api/check_visitor?mobile=9876543210").get_json()
        self.assertEqual(found["name"], "Ravi Kumar")
        self.assertNotIn("to_meet", found)


class TheGate(GatePassTest):
    def test_booked_visitor_from_arrival_to_exit(self):
        faculty, security, admin = (self.sign_in(w) for w in ("faculty.cse", "security", "admin"))
        self.book(faculty, purpose="Guest Lecture")
        found = security.get("/api/check_visitor?mobile=9876543210").get_json()
        self.assertTrue(found["is_booking"])
        self.assertEqual((found["to_meet"], found["purpose"]), ("Farida Faculty", "Guest Lecture"))
        saved = self.enter(security, image=PHOTO, purpose=found["purpose"]).get_json()
        self.assertEqual(saved["pass_no"], "040127-001")
        photo = security.get(saved["photo_url"])
        self.assertEqual((photo.data, photo.mimetype), (JPEG, "image/jpeg"))
        self.assertIn("no-store", photo.headers["Cache-Control"])
        self.assertEqual(faculty.get("/api/faculty/bookings").get_json()["summary"]["arrived"], 1)
        self.assertEqual(security.get("/api/security/stats").get_json(), {
            "status": "success", "active_visitors": 1, "today_entries": 1})
        with at("11:30:00"):
            self.assertEqual(security.get("/api/get_active_visitors").get_json()[0]["duration"], "1h 30m")
            out = security.post("/api/checkout_visitor", json={"visitor_id": saved["pass_id"]})
            self.assertEqual(out.get_json()["out_time"], "11:30 AM")
            again = security.post("/api/checkout_visitor", json={"visitor_id": saved["pass_id"]})
            self.assertEqual(again.status_code, 404)
        page = admin.get("/dashboard").get_data(as_text=True)
        for shown in ("040127-001", "Guest Lecture", "Out: 11:30 AM"):
            self.assertIn(shown, page)

    def test_a_booking_for_another_day_stays_open(self):
        faculty, security = self.sign_in("faculty.cse"), self.sign_in("security")
        self.book(faculty, day="2027-01-05")
        found = security.get("/api/check_visitor?mobile=9876543210").get_json()
        self.assertEqual((found["found"], found["booked_for"]), (False, "05-01-2027"))
        self.enter(security)
        self.assertEqual(self.store.recent_bookings()[0]["status"], "Pending")

    def test_the_same_visitor_twice(self):
        security = self.sign_in("security")
        self.enter(security)
        second = self.enter(security)
        self.assertEqual((second.status_code, second.get_json()["code"]), (409, "inside"))
        self.assertIn("already inside since 04-01-2027 10:00 AM", second.get_json()["message"])
        self.assertTrue(security.get("/api/check_visitor?mobile=9876543210").get_json()["inside_since"])
        self.assertEqual(self.enter(security, allow_second=True).status_code, 200)

    def test_two_gates_at_the_same_moment(self):
        security = [self.sign_in("security") for _ in range(8)]
        with ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(
                lambda pair: self.enter(pair[1], f"900000000{pair[0]}").get_json(), enumerate(security)))
            same = sorted(pool.map(lambda c: self.enter(c, "9111111111").status_code, security[:4]))
        self.assertEqual(sorted(r["pass_no"] for r in replies),
                         [f"040127-{n:03d}" for n in range(1, 9)])
        self.assertEqual(same, [200, 409, 409, 409])

    def test_exit_times(self):
        security = self.sign_in("security")
        visit = self.enter(security).get_json()["pass_id"]

        def leave(when, day):
            return security.post("/api/checkout_visitor", json={
                "visitor_id": visit, "custom_time": when, "custom_date": day}).status_code
        with at("09:00:00", "2027-01-06"):
            self.assertEqual(leave("23:00", "2027-01-06"), 400)
            self.assertEqual(leave("09:59", DAY), 400)
            self.assertEqual(leave("nonsense", DAY), 400)
            row = security.get("/api/get_active_visitors").get_json()[0]
            self.assertTrue(row["is_previous_day"])
            self.assertEqual(leave("08:15", "2027-01-05"), 200)
        saved = self.store.get_visitor(visit)
        self.assertEqual((saved["out_time"], saved["out_date"]), ("2027-01-05 08:15:00", "2027-01-05"))
        self.assertEqual(self.store.count_exits("2027-01-05"), 1)

    def test_bad_photos_and_numbers(self):
        security = self.sign_in("security")
        fake = "data:image/png;base64," + base64.b64encode(JPEG).decode()
        huge = "data:image/jpeg;base64," + base64.b64encode(JPEG + b"0" * 720_000).decode()
        for bad in ({"image": fake}, {"image": huge}, {"image": "x"}, {"mobile": "123"}, {"name": ""}):
            self.assertEqual(self.enter(security, **bad).status_code, 400)
        self.assertEqual(self.store.count_visitors(), 0)

    def test_nothing_is_half_saved(self):
        self.book(self.sign_in("faculty.cse"))
        security = self.sign_in("security")
        # A photo too large for the database makes the whole save fail.
        with patch.object(gate, "decode_photo_data_url", return_value=(b"0" * 1_200_000, "image/jpeg")):
            self.assertEqual(self.enter(security, image=PHOTO).status_code, 503)
        self.assertEqual(self.store.count_visitors(), 0)
        self.assertEqual(self.store.recent_bookings()[0]["status"], "Pending")


class Reports(GatePassTest):
    def test_filters_and_csv(self):
        security, admin = self.sign_in("security"), self.sign_in("admin")
        self.enter(security, name="=HYPERLINK(1)", vehicle="TN 01")
        self.enter(security, "9000000001", department="IT", purpose="Inspection")
        with at("10:00:00", "2027-01-05"):
            self.enter(security, "9000000002")

        def found(**filters):
            reply = admin.post("/api/admin/filter_data", json={"from": DAY, "to": DAY, **filters})
            return len(reply.get_json()["data"])
        self.assertEqual((found(), found(to="2027-01-05"), found(department="IT"), found(q="tn 01"),
                          found(status="out"), found(q="inspection")), (2, 3, 1, 1, 0, 1))
        self.assertEqual(admin.post("/api/admin/filter_data", json={"from": "x", "to": DAY}).status_code, 400)
        report = admin.get(f"/api/admin/download_report?from={DAY}&to={DAY}").get_data(as_text=True)
        self.assertIn("040127-001", report)
        self.assertIn("'=HYPERLINK(1)", report)
        self.assertEqual(self.sign_in("faculty.cse").get("/api/admin/download_report").status_code, 403)

    def test_names_cannot_run_as_code(self):
        security, admin = self.sign_in("security"), self.sign_in("admin")
        self.enter(security, name="</script><script>alert(1)</script>")
        self.assertNotIn("<script>alert(1)", admin.get("/dashboard").get_data(as_text=True))


class TheBackup(GatePassTest):
    PHOTO = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"face" * 50).decode()

    def key(self):
        return self.sign_in("admin").post("/api/admin/backup/key").get_json()["key"]

    def get(self, key, query=""):
        return gate.app.test_client().get(
            "/api/backup" + query, headers={"Authorization": f"Bearer {key}"})

    def report(self, key, **body):
        return gate.app.test_client().post(
            "/api/backup", json=body, headers={"Authorization": f"Bearer {key}"})

    def test_only_the_admin_makes_a_key(self):
        for who in ("principal", "faculty.cse", "security"):
            client = self.sign_in(who)
            self.assertEqual(client.post("/api/admin/backup/key").status_code, 403)
            self.assertEqual(client.get("/api/backup/setup").status_code, 404)
            self.assertNotIn("Set up the server PC", client.get("/dashboard").get_data(as_text=True))
        self.assertEqual(gate.app.test_client().post("/api/admin/backup/key").status_code, 403)

    def test_only_the_newest_key_works(self):
        old = self.key()
        self.assertEqual(self.get(old).status_code, 200)
        new = self.key()
        self.assertEqual(self.get(new).status_code, 200)
        for wrong in (old, "", "gbk_" + "a" * 43, "obk_" + "a" * 43, new + "x"):
            self.assertEqual(self.get(wrong).status_code, 401, wrong)
            self.assertEqual(self.report(wrong, action="failed", error="x").status_code, 401)
        self.assertNotIn(new, str(self.store.db.collection("backup").document("state").get().to_dict()))
        # A signed-in admin without the key gets nothing either.
        self.assertEqual(self.sign_in("admin").get("/api/backup?sheet=visitors").status_code, 401)

    def test_everything_is_in_it(self):
        self.book(self.sign_in("faculty.cse"))
        saved = self.enter(self.sign_in("security"), image=self.PHOTO, laptop="Dell \"5\"").get_json()
        key = self.key()
        sheets = {s["name"]: s for s in self.get(key).get_json()["sheets"]}
        self.assertEqual(list(sheets), ["visitors", "bookings", "staff"])
        rows = {name: self.get(key, f"?sheet={name}").get_json()["rows"] for name in sheets}
        self.assertEqual({n: len(r) for n, r in rows.items()}, {"visitors": 1, "bookings": 1, "staff": 5})
        for name, sheet in sheets.items():
            self.assertTrue(all(len(r["cells"]) == len(sheet["columns"]) for r in rows[name]))
        visit = dict(zip(sheets["visitors"]["columns"], rows["visitors"][0]["cells"]))
        self.assertEqual(visit["Pass Number"], saved["pass_no"])
        self.assertEqual(visit["Photo File"], f"Photos\\{DAY[:7]}\\{saved['pass_no']}_{saved['pass_id']}.jpg")
        self.assertEqual(rows["bookings"][0]["cells"][1], "Arrived")
        # The full records match the database exactly.
        for name in sheets:
            for row in rows[name]:
                stored = self.store.db.collection(name).document(row["id"]).get().to_dict()
                record = json.loads(row["raw"])
                self.assertEqual(record.pop("id"), row["id"])
                stored.pop("id", None)
                self.assertEqual(record, stored)
                self.assertTrue(row["raw"].startswith('{"id":"%s",' % row["id"]))
                self.assertNotIn("\n", row["raw"])
        photo = self.get(key, f"?photo={saved['pass_id']}")
        self.assertEqual(photo.data, base64.b64decode(self.PHOTO.split(",")[1]))
        self.assertEqual(self.get(key, "?photo=nobody").status_code, 404)

    def test_every_change_is_fetched_the_next_night(self):
        faculty, security, key = self.sign_in("faculty.cse"), self.sign_in("security"), self.key()
        for n in range(3):
            self.book(faculty, mobile=f"987654321{n}")
        visit = self.enter(security, mobile="9000000001").get_json()["pass_id"]

        def changed(name):
            return [r["id"] for r in self.get(key, f"?sheet={name}&since={since}").get_json()["rows"]]

        def now():
            return self.get(key).get_json()["now"]
        since = now()
        self.assertEqual((changed("visitors"), changed("bookings")), ([], []))
        security.post("/api/checkout_visitor", json={"visitor_id": visit, "exit_type": "current"})
        self.assertEqual(changed("visitors"), [visit])
        booked = sorted(self.store.bookings_by("faculty.cse@gatepass.test"), key=lambda b: b["visitor_mobile"])
        self.enter(security, mobile="9876543210")  # arrived
        self.store.cancel_booking(booked[1]["id"], gate.datetime.now(gate.IST))
        with at("17:00:00"):
            self.store.pending_bookings(gate.datetime.now(gate.IST))  # closes the third
        self.assertEqual(sorted(changed("bookings")), sorted(b["id"] for b in booked))
        self.assertEqual(self.get(key, "?sheet=visitors&since=nonsense").status_code, 400)
        self.assertEqual(self.get(key, "?sheet=backup").status_code, 400)

    def test_long_lists_come_in_pages(self):
        for n in range(7):
            # Same moment, and one record from before `changed_at` existed.
            record = {"id": f"v{n}", "name": str(n), "date": DAY, "has_photo": False}
            self.store.visitors.document(f"v{n}").set(
                record if n == 3 else dict(record, changed_at="2026-01-01T00:00:00.000000Z"))
        key = self.key()
        with patch("backup.PAGE_SIZE", 2):
            for since, expected in (("", 7), ("2025-12-31T00:00:00.000Z", 6)):
                seen, after = [], ""
                while after is not None:
                    page = self.get(key, f"?sheet=visitors&since={since}&after={after}").get_json()
                    seen += [r["id"] for r in page["rows"]]
                    after = page["next"]
                self.assertEqual(len(seen), expected)
                self.assertEqual(len(set(seen)), expected)

    def test_the_admin_sees_how_it_went(self):
        import backup
        from datetime import timedelta, timezone
        admin = self.sign_in("admin")

        def page():
            return admin.get("/dashboard").get_data(as_text=True)
        self.assertIn("backup isn&#39;t set up yet".replace("&#39;", "'"), page())
        key = self.key()
        self.assertNotIn("set up yet", page())
        good = {"action": "saved", "file": "GatePass_1.xlsx", "visitors": 5, "photos": 4, "computer": "PC-1"}
        for bad in ({"visitors": -1}, {"visitors": "5"}, {"photos": None}, {"action": "other"}):
            self.assertEqual(self.report(key, **dict(good, **bad)).status_code, 400, bad)
        self.report(key, action="failed", error="No <b>internet</b>")
        self.assertIn("No &lt;b&gt;internet", page())
        self.assertEqual(self.report(key, **good).status_code, 200)
        self.assertNotIn("internet&lt;", page())
        self.assertIn("GatePass_1.xlsx", page())
        self.report(key, **dict(good, visitors=3))
        self.assertIn("Keep the older files", page())
        later = real_datetime.now(timezone.utc)
        self.assertFalse(backup.describe_state(later + timedelta(hours=25))["late"])
        self.assertTrue(backup.describe_state(later + timedelta(hours=27))["late"])

    def test_the_setup_file(self):
        reply = self.sign_in("admin").get("/api/backup/setup", base_url="https://gatepass.asmesrit.com")
        self.assertEqual(reply.status_code, 404)  # signed in on another address
        content = self.sign_in("admin").get("/api/backup/setup").get_data(as_text=True)
        self.assertIn("$site = 'http://localhost'", content)
        for part in ("#---SETUP---", "#---PROGRAM---", "'Gate Pass Daily Backup'"):
            self.assertIn(part, content)
        self.assertNotIn("__SITE__", content)


class WhenTheDatabaseIsDown(GatePassTest):
    def test_people_get_a_clear_message(self):
        from google.api_core.exceptions import ServiceUnavailable
        client = self.sign_in("security")
        with patch.object(gate, "get_store", side_effect=ServiceUnavailable("down")):
            reply = client.get("/api/get_active_visitors")
            self.assertEqual(reply.status_code, 503)
            self.assertIn("try again", reply.get_json()["message"])
            self.assertEqual(client.get("/api/health").status_code, 503)
        self.assertEqual(client.get("/api/health").status_code, 200)

    def test_too_many_saving_at_once_is_not_a_crash(self):
        from google.api_core.exceptions import Aborted
        client = self.sign_in("security")
        with patch("store.time.sleep"), patch.object(
                self.store.db, "transaction", side_effect=Aborted("busy")):
            self.assertEqual(self.enter(client).status_code, 503)

    def test_every_page_has_the_safety_headers(self):
        page = gate.app.test_client().get("/")
        self.assertEqual(page.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertTrue(re.search("Only staff added by the admin", page.get_data(as_text=True)))


if __name__ == "__main__":
    unittest.main()
