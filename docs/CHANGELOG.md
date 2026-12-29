# Changelog

## Nightly backup

- A program on the server PC saves visits, bookings, staff and visitor photos every
  night at 11:59 PM, next to the Outpass backup. See `SERVER_PC_BACKUP_SETUP.md`.
- The admin has a Backup page, and sees a warning when a night is missed.

## Moved to Firebase

- Staff, visitors, bookings and photos are kept in Firestore instead of Google
  Sheets and Google Drive. Saving is all-or-nothing, so two people can no longer
  overwrite each other.
- Visitor photos are kept in the database in a smaller size.
- New Principal role: books visitors and sees every visit, changes nothing else.
- The admin adds, changes and removes staff in the app. Changes reach people who
  are signed in within a minute. The last admin can't be removed.
- Student college emails are refused, unless the admin ticks "Allow this student
  email" for that person on the Staff page.
- Bookings have a visit date and close at 4:55 PM that day if unused.
- Security is warned when a visitor is already inside.
- Short pass numbers such as `291226-001`. The purpose is saved and printed.
- Mobile numbers must have 10 digits. Names can't run as formulas in the report.

## New look, matching the Outpass app

- The login page and all three dashboards use the same colours, header, cards,
  tables, buttons and footer as the Outpass app. They share one layout,
  `templates/base.html`; menu behaviour is in `static/shell.js`.
- The dashboard tabs are in the header, and in a slide-out menu on phones and
  tablets. All Apps and Log Out are in the user menu.
- "Appointments" are now called "Bookings", and some tab names are shorter.
- The printed pass keeps its layout; its heading is now green instead of blue.
- No change to data, sign-in rules or the Google Sheets.

## Link to the SRIT Apps portal

- The login page and all three dashboards have an "All Apps" link to the portal.
  Its address is `https://apps.asmesrit.com`, or the optional `PORTAL_URL` setting.
- The header fits on phones; small phones hide the name in the Admin header.

## Exit dates and dashboard safety

- Checkout now saves the exit date as well as the time. The existing `out time`
  column holds both, for example `2026-12-23 17:30:00`, so the sheet needs no
  new column. Older rows with only a time still work.
- Security and Admin can choose the exit date when entering a custom exit time.
  Exit times in the future or before the entry are refused.
- The exit date is shown when the visitor left on a different day, and the CSV
  report has a new last column, `Out Date`.
- "Today's Checkouts" counts visitors who left today, including those who
  entered on an earlier day.
- Visitor names can no longer run as code in the Admin dashboard, and names
  with an apostrophe no longer break its buttons.

## Cloud storage restart

- Split role profiles and visitor/booking records into separate Google
  spreadsheets.
- Require the verified college-domain sign-in email to match an `Access`
  worksheet row with a valid `Faculty`, `Security`, or `Admin` role.
- Require only `Email` and `Role` in the Access worksheet; `Name` and `Dept`
  are optional.
- Store new visitor photos in private Drive folders named by date, with photo
  numbers restarting at 1 each day.
- Require the photo root folder to be inside a Google Workspace Shared Drive
  because service accounts do not have personal Drive storage quota.
- Map the requested Visitors and Bookings worksheet headings to the app's
  internal fields, and store a protected app photo path alongside the private
  Drive file reference.
- Start the camera when Security opens Entry, use a fallback camera when the
  preferred facing mode is unavailable, and show actionable permission errors.
- Replaced the previous `.env` values with a blank configuration for the new
  spreadsheet IDs, Drive root folder, and Firebase settings.
- Removed the transitional MySQL migration bridge and dependencies.
