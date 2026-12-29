# How Gate Pass works

A Flask app (`app.py`) on Vercel. Sign-in and all data are in one Firebase project.

| File | What it does |
|---|---|
| `app.py` | Pages, rules about who may do what, dates and reports |
| `store.py` | Everything that reads or writes the database |
| `templates/`, `static/` | The screens. The admin and the principal share `admin_dashboard.html` |
| `firestore.rules` | Closes the database to everyone except the app's server |
| `run_local.py`, `tests/` | The local test copy and the tests. See [HOW_TO_RUN.md](HOW_TO_RUN.md) |
| `backup.py`, `backup-program/` | The nightly backup: what the server PC reads, and the program that runs there. See [SERVER_PC_BACKUP_SETUP.md](SERVER_PC_BACKUP_SETUP.md) |
| `scripts/` | Used once to move the old Google Sheets data |

## Sign-in

People sign in with Google. The server checks the Google token, then looks for the email in `staff`. Each request checks the person again (remembered for 60 seconds), so removing someone or changing their role takes effect within a minute.

## Data

| Collection | One record per |
|---|---|
| `staff` | Person who can sign in |
| `visitors` | Visit |
| `photos` | Visitor photo, up to 700 KB, usually far less |
| `bookings` | Visitor announced in advance |
| `counters` | Day, for the pass number `DDMMYY-001` |
| `backup` | One record: the backup key's fingerprint and the last result |

- An entry, its photo, its pass number and the booking it uses are saved together, or not at all.
- A booking is **Pending**, **Arrived**, **Cancelled** or **Closed**. It closes at 4:55 PM on the visit date if nobody came. That is worked out from the time, so no timer is needed; the record is updated the next time open bookings are read.
- One visitor (by mobile number) can have one open booking per date.
