# Google, Firebase, Sheets, and Drive setup

This guide starts from a new configuration for this Flask gate-pass app. Follow
the steps in order. Never paste a private key, `.env` value, or visitor data
into chat or commit it to source control.

## What each Google/Firebase value does

| Value | Where it comes from | Purpose |
| --- | --- | --- |
| Firebase web `apiKey`, `authDomain`, `projectId`, `appId` | Firebase Console, Web app configuration | Lets the browser use Firebase Google sign-in. The web API key is public client configuration, not a service-account key. |
| Firebase Admin JSON | Firebase Console, Project settings → Service accounts | Lets Flask verify Firebase ID tokens. Keep this private. |
| Google service-account JSON | Google Cloud Console → IAM & Admin → Service Accounts | Lets the server access the spreadsheets and private Drive folder shared with that service account. Keep this private. |
| Spreadsheet and Drive folder IDs | Copied from their URLs | Tell the app which files to open. These IDs are configuration, not credentials. |

You do **not** create a Google API key or OAuth client ID for server-side
Sheets/Drive access. Enable the Google Sheets API and Drive API, create a
service account, then share the files with its email address. Use separate
Firebase Admin and Google Sheets/Drive JSON keys; do not copy private key
contents into `.env`.

## 1. Create the Firebase project and sign-in app

1. Open [Firebase Console](https://console.firebase.google.com/) and create a
   project for this gate-pass app. If one already exists, select it.
2. Select the gear icon → **Project settings** → **General**. Note the
   **Project ID**; it will be used as `FIREBASE_PROJECT_ID`.
3. Under **Your apps**, select the Web icon (`</>`) to register a web app.
   Give it a name such as `Gate Pass Web`. Hosting setup is not required for
   local development.
4. Copy the web app configuration values `apiKey`, `authDomain`, `projectId`,
   and `appId`. Do not copy a service-account private key into this web
   configuration.
5. In **Build → Authentication → Get started → Sign-in method**, enable
   **Google** and choose the support email if prompted.
6. In **Authentication → Settings → Authorized domains**, ensure `localhost`
   is listed for local testing. Add your actual hostname when deploying; do
   not include a scheme, port, or path.

The browser signs the person in with Google. The server verifies the Firebase
ID token and then checks the signed-in email against the `Access` worksheet.
The Google sign-in provider by itself does not grant application access.

## 2. Get the Firebase Admin JSON key

1. In Firebase Console, open **Project settings → Service accounts**.
2. Select **Generate new private key** and confirm the download.
3. Store the downloaded JSON in a private folder outside this repository, for
   example `C:\Users\YourName\Secure\firebase-admin.json`.
4. Set `FIREBASE_SERVICE_ACCOUNT_FILE` to that file's full path in `.env`.
   Never paste the JSON contents into `.env`, a document, or a chat.

## 3. Enable Sheets and Drive APIs; create a Google service account

1. Open [Google Cloud Console](https://console.cloud.google.com/) and select
   the **same project ID** used by Firebase.
2. Open **APIs & Services → Library**. Search for and enable:
   - **Google Sheets API**
   - **Google Drive API**
3. Open **IAM & Admin → Service Accounts → Create service account**. Name it
   something recognizable, such as `gate-pass-storage`. No broad project
   Owner/Editor role is needed just to access files that you explicitly share
   with this account.
4. Open the new service account → **Keys → Add key → Create new key → JSON**.
   Download the key and store it outside the repository, for example
   `C:\Users\YourName\Secure\gate-pass-storage.json`.
5. In the service-account details, copy its email address (it ends in
   `iam.gserviceaccount.com`). You will share the spreadsheets and Drive
   folder with this email. You can also read the `client_email` value in the
   JSON locally; do not share the JSON or its `private_key`.
6. Set `GOOGLE_SERVICE_ACCOUNT_FILE` to the JSON file's full path in `.env`.

## 4. Create the Members/Access spreadsheet (login allowlist)

1. In [Google Sheets](https://sheets.google.com/), create a spreadsheet named
   `Gate Pass Members`.
2. Rename its worksheet tab to exactly `Access` (the tab name is
   case-sensitive).
3. In row 1, enter these headers. Only `email` and `role` are required;
   `name` and `department` are optional:

   ```text
   email | role | name | department
   ```

4. Add one row per person who is allowed to sign in. Example:

   ```text
   faculty.cse@sritcbe.ac.in | Faculty | Faculty Member | CSE
   security@sritcbe.ac.in | Security | Security User | CSE
   admin@sritcbe.ac.in | Admin | Admin User | ADMIN
   ```

5. Use only these role values: `Faculty`, `Security`, or `Admin`. The app
   compares email addresses without regard to case or surrounding spaces, but
   enter the person's actual Google sign-in email.
6. Copy the spreadsheet ID from its URL: it is the text between `/d/` and
   `/edit`. Set it as `GOOGLE_ACCESS_SHEET_ID`.
7. Share the spreadsheet with the Google service-account email from step 3.
   Grant **Viewer** access if this is a separate Members spreadsheet. The app
   only reads this list.

**Sign-in rule:** the verified Google email must exactly match an email row in
`Access` (case-insensitive). A valid college-domain email that is not listed
is denied. A listed row with a blank or unsupported role is also denied.
`Name` and `department` are optional display information; they do not replace
the email match. The existing app also restricts sign-in to the configured
`AUTHORIZED_EMAIL_DOMAIN`.

## 5. Create the Visitors and Bookings spreadsheet

1. Create a second Google spreadsheet named `Gate Pass Records`.
2. Rename the first worksheet tab to exactly `Visitors`.
3. Add a second tab named exactly `Bookings`.
4. Paste the following exact, case-sensitive header rows into cell A1 of the
   respective tabs. Keep every column, including system-generated columns;
   the app validates the full schema.
5. Copy this spreadsheet's ID from the URL and set it as
   `GOOGLE_DATA_SHEET_ID`.
6. Share this spreadsheet with the Google service-account email as **Editor**
   because the app appends and updates visitor/booking rows.

### `Visitors` tab — paste into A1

```text
id	date	in time	mobile	name	designation	company	laptop	tomeet	dept	photoURL	out time	Security id	Vehicle number	created_at	photo_mime_type	photo_number	photo_folder_name
```

The Security entry form asks for visitor mobile, name, designation, company or
place, laptop, vehicle number, host, department, and a captured photo. Mobile,
name, host, department, and photo are required by the server; designation,
company, laptop, and vehicle can be left blank. The app generates the pass ID,
date/time, Security ID (the signed-in Security email), and photo references.
When `photoURL` is the only photo-reference column, it stores the private Drive
file ID needed by the server; despite the heading, it is not a public URL. The
app serves photos through its protected `/api/photo/<visitor-id>` endpoint.
Photo bytes are stored in Drive, not in the spreadsheet. The app accepts these
display headers and its internal field names (for example, `in_time`,
`to_meet`, `department`, `entered_by`, and `vehicle_number`).

### `Bookings` tab — paste into A1

```text
id	time	faculty email	faculty name	department	mobile	name	purpose	status	company	vehicle number	created_at	updated_at
```

The booking form asks for visitor mobile, name, organization, vehicle number,
and purpose. The signed-in Faculty member supplies the host identity and
department; Admin can enter host details. The app generates the booking ID,
timestamp, status, and booking-user email. Visitor name, mobile, and purpose
are required. The app maps these headings to its internal fields
(`booking_time`, `booked_by_email`, `host_name`, `host_department`,
`visitor_mobile`, `visitor_name`, and `vehicle_number`).

Do not add passwords, Firebase tokens, service-account keys, or unrelated
personal information to these tabs. The app also needs its system columns, so
do not remove those columns even when staff do not type those values. If an
older worksheet already has a separate `photo_file_id` column, keep it; the
app supports both layouts.

If you already created these tabs using the earlier header rows, make a
spreadsheet backup before changing them. The app recognizes the earlier
internal header names. Do not reorder or replace a populated header row without
moving its existing data to the matching columns.

## 6. Create the private visitor-photo folder

**Important:** Google service accounts do not have personal Drive storage
quota. A folder in someone's **My Drive** (even if shared with the service
account) cannot be used for photo uploads. The app requires a folder inside a
Google Workspace Shared Drive.

1. Sign in to Google Drive with your college/work account and open
   [Google Drive](https://drive.google.com/).
2. In the left sidebar select **Shared drives → New** and create a shared drive
   such as `Gate Pass Storage`. If Shared drives is missing or creation is
   blocked, ask your Google Workspace administrator whether Shared Drives are
   available and permitted for your organization.
3. Open the shared drive and create a folder inside it named `Gate Pass Photos`.
   Do not use a folder under **My Drive**.
4. Add the Google service-account email as a member of the shared drive with
   **Content manager** access. If your organization's policy blocks adding the
   service account, ask the Workspace administrator to allow it. Do not make
   the drive or folder public.
5. Open `Gate Pass Photos` and copy its ID from the URL (the text after
   `/folders/`). Set this value as `GOOGLE_DRIVE_ROOT_FOLDER_ID`.

The app creates a private daily subfolder named `DD-MM-YYYY` and uploads
captured JPEG or PNG photos there. The Visitors row stores the file ID, MIME
type, number, and folder name. Only signed-in Admin and Security users can
retrieve a photo through the app. A browser camera requires a secure context:
`localhost` works for local development; deployed sites must use HTTPS.
Open the Security dashboard's **Entry** tab to start the camera and allow
camera access when the browser prompts. The camera preview requests the
environment-facing camera when available and falls back to another camera.

If your Google account does not have Shared Drives, service-account uploads
cannot work with this setup. Ask your Workspace administrator to provide a
Shared Drive or use a separately designed OAuth flow that uploads on behalf of
an authorized human Google account. Do not try to solve the quota error by
creating more service-account keys or by making My Drive photos public.

For official details, see [Create a shared drive](https://support.google.com/a/users/answer/9310249)
and [Google Drive API shared-drive support](https://developers.google.com/workspace/drive/api/guides/about-shareddrives).

## 7. Fill in `.env`

Open the local `.env` file and fill in the values below. Use the actual IDs,
Firebase web configuration, and full local paths to the two JSON files. Keep
`.env` private and do not commit it.

```dotenv
FLASK_SECRET_KEY=<generate-a-long-random-value>
FIREBASE_SERVICE_ACCOUNT_FILE=C:\Users\YourName\Secure\firebase-admin.json
FIREBASE_PROJECT_ID=<firebase-project-id>
FIREBASE_API_KEY=<firebase-web-app-api-key>
FIREBASE_AUTH_DOMAIN=<firebase-project-id>.firebaseapp.com
FIREBASE_APP_ID=<firebase-web-app-id>
AUTHORIZED_EMAIL_DOMAIN=sritcbe.ac.in
GOOGLE_SERVICE_ACCOUNT_FILE=C:\Users\YourName\Secure\gate-pass-storage.json
GOOGLE_ACCESS_SHEET_ID=<members-spreadsheet-id>
GOOGLE_DATA_SHEET_ID=<records-spreadsheet-id>
GOOGLE_DRIVE_ROOT_FOLDER_ID=<drive-folder-id>
COOKIE_SECURE=false
```

Generate a Flask secret locally in PowerShell; copy the output directly into
`.env`, not into chat:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Use `COOKIE_SECURE=false` only for local HTTP testing. Set it to `true` for a
deployed HTTPS site.

## 8. Start and check the setup

From the repository folder in PowerShell:

1. Install the project's dependencies if they are not installed:
   `python -m pip install -r requirements.txt`
2. Run the tests: `python -m unittest test_cloud_services`
3. Start the server: `python app.py`.
4. Open `http://localhost:8080` and sign in using a verified college Google
   account that has an `Access` row. Confirm that an unlisted test account is
   denied.
5. Check role behavior with one test row for each needed role. Only add
   trusted people as `Admin` or `Security`.
6. As Faculty, create a test booking. Confirm it appears in `Bookings`.
7. As Security, capture a test photo and create a visitor entry. Confirm the
   row appears in `Visitors`, the file appears in Drive, and the app can show
   the photo. Test checkout as well.

Use test records and photos until the complete flow is verified.

## Troubleshooting

### Sign-in says the email is not listed

Add the same verified email address used by Google sign-in to the `email`
column in the `Access` tab, with a valid `Faculty`, `Security`, or `Admin`
role. Check for typos and duplicate email rows.

### Sheets returns `403` or says the service account cannot access a spreadsheet

Confirm the spreadsheet ID in `.env` is copied from that workbook's URL. Share
the workbook with the `client_email` belonging to the JSON configured by
`GOOGLE_SERVICE_ACCOUNT_FILE`. The Members workbook needs Viewer access; the
records workbook needs Editor access. After changing `.env`, restart Flask.

### Drive upload says service accounts do not have storage quota

This means `GOOGLE_DRIVE_ROOT_FOLDER_ID` points to a folder in **My Drive**.
Create or ask your Workspace administrator for a Shared Drive, create the
photo folder inside it, add the service account as a **Content manager**, and
update `GOOGLE_DRIVE_ROOT_FOLDER_ID` to that folder's ID. A folder merely
shared from My Drive does not give the service account storage quota.

### The configured service-account file does not exist

Confirm the file path in `GOOGLE_SERVICE_ACCOUNT_FILE` is the actual full path
to the Google service-account JSON, not the Firebase web API key or a path to
a folder. Check locally without printing any credential contents:

```powershell
python -c "import os; from dotenv import load_dotenv; load_dotenv(dotenv_path='.env'); print(os.path.isfile(os.getenv('GOOGLE_SERVICE_ACCOUNT_FILE', '')))"
```

### Firebase reports `auth/unauthorized-domain`

In Firebase Console, open **Authentication → Settings → Authorized domains**
and add the hostname in the browser address bar. For local testing, use
`localhost` and open `http://localhost:8080`.

### The camera preview is blank or camera access is blocked

1. Open the app at `http://localhost:8080` on the same computer, or use an
   HTTPS address when testing from another device. Browsers block camera access
   on ordinary HTTP network addresses.
2. Select **Entry** in the Security dashboard, then allow camera access in the
   browser prompt. If permission was previously blocked, open the browser's
   site settings, change Camera to **Allow**, reload, and select **Entry**
   again.
3. Close other apps or browser tabs using the camera, then press
   **Start / Retry Camera**.
4. If there is no camera available, connect or enable one and retry. The app
   uses a rear-facing camera when available and can fall back to another camera.

### Firebase sign-in is unavailable or token verification fails

Check that `FIREBASE_PROJECT_ID`, the four Web app values, and
`FIREBASE_SERVICE_ACCOUNT_FILE` all belong to the same Firebase project. Make
sure Google sign-in is enabled under **Authentication → Sign-in method**.
Never use the Firebase web API key as a service-account credential.

## If a key has been exposed

If a service-account JSON was committed to a repository or shared publicly,
delete/revoke that key in the relevant Cloud/Firebase project and create a
replacement. Removing the file from the latest working tree alone does not
invalidate an exposed key.
