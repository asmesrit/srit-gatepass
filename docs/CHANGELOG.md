# Changelog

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
