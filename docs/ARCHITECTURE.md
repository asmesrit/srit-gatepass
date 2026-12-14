# Current cloud architecture

## Sign-in and roles

The browser uses Firebase Authentication with Google sign-in. Flask verifies
the Firebase ID token, requires a verified email in the configured college
domain, and requires that email to match a row in the `Access` worksheet.
Unlisted email addresses cannot sign in.

The Access worksheet requires `Email` and `Role`. Optional `Name` and `Dept`
columns provide display information. Headers are matched without case
sensitivity. A matching row must assign `Faculty`, `Security`, or `Admin`.

## Separate spreadsheets

The app uses two Google spreadsheet files:

- **Members workbook:** worksheet tab `Access`, containing each allowed
  employee's `Email` and `Role`; `Name` and `Dept` are optional.
- **Operational workbook:** a separate spreadsheet, with `Visitors` and
  `Bookings` worksheet tabs.

`GOOGLE_ACCESS_SHEET_ID` and `GOOGLE_DATA_SHEET_ID` configure the two file IDs.
The Google service account needs Viewer access to the Members workbook and
Editor access to the operational workbook. It also needs Editor access to the
private Drive photo folder.

## Visitor photos

Photos are uploaded privately to a configured folder inside a Google Workspace
Shared Drive. Service accounts have no personal Drive storage quota, so My
Drive folders cannot be used for uploads. The service account needs Content
manager access to the Shared Drive. The app creates daily subfolders using
`DD-MM-YYYY`, for example `12-02-2026`, and names files sequentially (`1.jpg`,
`2.jpg`, …). The next date folder starts again at `1.jpg`. The Visitors
worksheet stores the Drive file ID, MIME type, folder name, and photo number.
Admin and Security sessions retrieve images through
`/api/photo/<visitor_id>`; Drive files are not made public.

Photo numbering uses a process-local lock. Run a single application process
for this deployment so concurrent workers cannot allocate the same number.

## Initial setup

Follow [GOOGLE_CLOUD_STORAGE_SETUP.md](./GOOGLE_CLOUD_STORAGE_SETUP.md) to
create the APIs and service accounts, prepare both spreadsheets and the Drive
folder, and fill the new `.env` values. The existing `.env` was replaced with
blank settings and is not included in source control.
