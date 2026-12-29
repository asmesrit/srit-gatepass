# Setting up the nightly backup of both apps on the server PC

This is done **once for each app**. Afterwards the PC saves everything every night at 11:59 PM by itself.

Outpass and Gate Pass each have their own key, setup file, folder and schedule. They run on the same PC, and a problem with one doesn't stop the other.

| | Outpass | Gate Pass |
|---|---|---|
| Admin page | **Settings > Daily Backup** | **Backup** |
| Setup file | `Outpass-Backup-Setup.cmd` | `GatePass-Backup-Setup.cmd` |
| Suggested folder | `D:\Outpass Backup` | `D:\Gate Pass Backup` |
| Name in Task Scheduler | Outpass Daily Backup | Gate Pass Daily Backup |

## Before you start

- The PC runs Windows 10, 11 or Server 2016 or newer, and its clock is set to India time.
- You can log in to the PC with an administrator account.
- You know the admin login of both apps.
- Ask IT to leave `*.asmesrit.com` out of the Sophos HTTPS scanning. Otherwise the backup may not reach the apps.
- Nothing has to be installed. Excel is only needed to open the files.

## Set it up

Do these steps on the server PC, first for one app and then for the other.

1. Open the app's website, sign in as **admin** and open its backup page.
2. Press **Create Key**, then **Copy Key**. The key is shown only once.
3. Download the setup file and double-click it.
   - If Windows says "Windows protected your PC", press **More info**, then **Run anyway**.
   - When Windows asks for permission, press **Yes**. A second black window opens. Use that one.
4. Answer the questions:

| Question | What to do |
|---|---|
| Folder for the backups | Press **Enter** to accept the suggested folder. Never give both apps the same folder |
| Second folder for a copy | Type a folder on another drive that already exists, such as `E:\Gate Pass Copy`. Press **Enter** to skip |
| Paste the backup key | Right-click to paste, then press **Enter**. Use the key of the same app |

5. Wait for the green **DONE** line. The first backup is saved.
6. Refresh the backup page in the app. It shows the time, the files and the computer's name.
7. Delete the setup file and sign out.

## Check it for 3 nights

Each morning, look at the backup page of both apps.

| Night | Outpass saved at about 11:59 PM | Gate Pass saved at about 11:59 PM |
|---|---|---|
| 1 | ☐ | ☐ |
| 2 | ☐ | ☐ |
| 3 | ☐ | ☐ |

On the second evening, shut the PC down before 11:59 PM and start it the next morning. The missed files should appear within about an hour.

## What Gate Pass saves

| File | Use it for |
|---|---|
| `GatePass_2026-12-29.xlsx` | Reading and printing in Excel. Sheets: Visitors, Bookings, Staff |
| `GatePass_2026-12-29.json` | Putting the data back into a database. It holds every detail of each record |
| `Photos\2026-12\291226-001_….jpg` | The visitors' photos, one folder per month |

The Excel and JSON files hold **everything so far**, not only that day. Each photo is saved once. The **Photo File** column in Excel says which photo belongs to which visit, and the long code in the photo's name is the visit's `id` in the JSON file.

Not included: the backup key, and the daily pass-number counter, which can be worked out from the visits.

What Outpass saves is listed in its own `SERVER_PC_BACKUP_SETUP.md`.

## Keep it safe

The files hold names, phone numbers and photos.

- Only administrators of the PC can open the folders. Windows may ask you to press **Continue**.
- Keep a second copy on another drive, in case the PC's disk fails.
- The apps warn the admin when the PC has less than 10 GB free. You can then move older Excel and JSON files to another drive. Keep the newest ones and the **Photos** folder.
- Never delete the **Program** folder, and never share a backup key.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Backup missed" in the app | Check that the PC is on and has internet. It tries again every hour |
| "The site refused the backup key" | Press **Replace Key** on that app's backup page, then run its setup again with the same folder |
| "The site did not answer properly" | Check the internet, then ask IT about the Sophos setting above |
| "The reply was not a photo" | The firewall is probably changing the replies. Ask IT about the same setting |
| "The second copy could not be saved" | Connect the second drive again |
| "belongs to the backup of another app" | Choose a different folder. Each app needs its own |
| "The file holds fewer visits than before" | Keep all older files and tell the developer |

**To save a backup straight away,** right-click **Back Up Now.cmd** in that app's folder and choose **Run as administrator**.

**To see what happened,** open `Program\backup.log` in that app's folder.

**To stop a backup,** open **Task Scheduler** in Windows and delete that app's task. The saved files stay.

**To move to a new PC,** copy both backup folders to it first. Then create new keys and run both setups there, choosing the same folders.
