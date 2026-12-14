import os
import re
import threading
from datetime import datetime
from io import BytesIO

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

from service_credentials import resolve_service_account


class DriveConfigurationError(RuntimeError):
    pass


class DriveStore:
    def __init__(self):
        self._lock = threading.RLock()
        self._service = None

    def _get_service(self):
        if self._service is not None:
            return self._service

        source_kind, source = resolve_service_account(
            [
                ("GOOGLE_SERVICE_ACCOUNT_JSON", "json"),
                ("GOOGLE_SERVICE_ACCOUNT_FILE", "file"),
                ("GOOGLE_APPLICATION_CREDENTIALS", "file"),
            ],
            DriveConfigurationError,
            "A valid Google service-account file or JSON configuration must be provided.",
        )
        if source_kind == "info":
            credentials = service_account.Credentials.from_service_account_info(
                source,
                scopes=["https://www.googleapis.com/auth/drive"],
            )
        else:
            if not os.path.isfile(source):
                raise DriveConfigurationError(
                    "A valid Google service-account file must be configured."
                )
            credentials = service_account.Credentials.from_service_account_file(
                source,
                scopes=["https://www.googleapis.com/auth/drive"],
            )
        self._service = build(
            "drive", "v3", credentials=credentials, cache_discovery=False
        )
        return self._service

    def _get_shared_drive_id(self, service, folder_id):
        metadata = service.files().get(
            fileId=folder_id,
            fields="id,mimeType,driveId",
            supportsAllDrives=True,
        ).execute()
        if metadata.get("mimeType") != "application/vnd.google-apps.folder":
            raise DriveConfigurationError(
                "GOOGLE_DRIVE_ROOT_FOLDER_ID must identify a Drive folder."
            )
        drive_id = metadata.get("driveId")
        if not drive_id:
            raise DriveConfigurationError(
                "Google service accounts cannot upload into My Drive because they "
                "have no storage quota. Set GOOGLE_DRIVE_ROOT_FOLDER_ID to a folder "
                "inside a Google Workspace Shared Drive and add the service account "
                "as a Content manager."
            )
        return drive_id

    @staticmethod
    def _shared_drive_list_params(drive_id):
        params = {
            "includeItemsFromAllDrives": True,
            "supportsAllDrives": True,
        }
        if drive_id:
            params.update({"corpora": "drive", "driveId": drive_id})
        return params

    def _get_or_create_daily_folder(
        self, service, root_folder_id, folder_name, drive_id=None
    ):
        query = (
            "'{}' in parents and name = '{}' and "
            "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        ).format(root_folder_id, folder_name)
        params = {
            "q": query,
            "pageSize": 100,
            "fields": "files(id,name)",
            "spaces": "drive",
        }
        params.update(self._shared_drive_list_params(drive_id))
        result = service.files().list(
            **params
        ).execute()
        folders = result.get("files", [])
        if folders:
            return folders[0]["id"]

        result = service.files().create(
            body={
                "name": folder_name,
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [root_folder_id],
            },
            fields="id",
            supportsAllDrives=True,
        ).execute()
        folder_id = result.get("id")
        if not folder_id:
            raise DriveConfigurationError(
                "Google Drive did not return a daily folder ID."
            )
        return folder_id

    def _next_photo_number(self, service, folder_id, drive_id=None):
        query = "'{}' in parents and trashed = false".format(folder_id)
        page_token = None
        highest_number = 0
        while True:
            params = {
                "q": query,
                "pageSize": 1000,
                "fields": "nextPageToken,files(name,mimeType)",
                "spaces": "drive",
            }
            params.update(self._shared_drive_list_params(drive_id))
            if page_token:
                params["pageToken"] = page_token
            result = service.files().list(**params).execute()
            for item in result.get("files", []):
                if item.get("mimeType") == "application/vnd.google-apps.folder":
                    continue
                match = re.fullmatch(r"(\d+)\.(?:jpg|jpeg|png)", item.get("name", ""), re.I)
                if match:
                    highest_number = max(highest_number, int(match.group(1)))
            page_token = result.get("nextPageToken")
            if not page_token:
                return highest_number + 1

    def upload_photo(self, image_bytes, mime_type, folder_name):
        extensions = {"image/jpeg": "jpg", "image/png": "png"}
        extension = extensions.get(mime_type)
        if not extension:
            raise DriveConfigurationError("Unsupported visitor photo type.")

        try:
            datetime.strptime(folder_name, "%d-%m-%Y")
        except (TypeError, ValueError) as error:
            raise DriveConfigurationError(
                "Photo folder name must use DD-MM-YYYY format."
            ) from error

        root_folder_id = os.getenv("GOOGLE_DRIVE_ROOT_FOLDER_ID", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", root_folder_id):
            raise DriveConfigurationError(
                "GOOGLE_DRIVE_ROOT_FOLDER_ID must be configured with a valid Drive folder ID."
            )

        media = MediaIoBaseUpload(BytesIO(image_bytes), mimetype=mime_type, resumable=False)
        with self._lock:
            service = self._get_service()
            drive_id = self._get_shared_drive_id(service, root_folder_id)
            folder_id = self._get_or_create_daily_folder(
                service, root_folder_id, folder_name, drive_id
            )
            photo_number = self._next_photo_number(service, folder_id, drive_id)
            metadata = {
                "name": "{}.{}".format(photo_number, extension),
                "mimeType": mime_type,
                "parents": [folder_id],
            }
            result = service.files().create(
                body=metadata,
                media_body=media,
                fields="id",
                supportsAllDrives=True,
            ).execute()
        file_id = result.get("id")
        if not file_id:
            raise DriveConfigurationError("Google Drive did not return a file ID.")
        return file_id, photo_number

    def download_photo(self, file_id):
        with self._lock:
            service = self._get_service()
            request = service.files().get_media(
                fileId=file_id, supportsAllDrives=True
            )
            output = BytesIO()
            downloader = MediaIoBaseDownload(output, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
            return output.getvalue()

    def delete_photo(self, file_id):
        with self._lock:
            self._get_service().files().delete(
                fileId=file_id, supportsAllDrives=True
            ).execute()


_store = None
_store_lock = threading.Lock()


def get_drive_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = DriveStore()
        return _store
