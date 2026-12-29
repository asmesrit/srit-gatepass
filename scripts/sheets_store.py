import os
import threading

import gspread

from service_credentials import resolve_service_account


ACCESS_COLUMNS = {"email", "role"}

REQUIRED_COLUMNS = {
    "Visitors": {
        "id", "date", "in_time", "mobile", "name", "designation", "company",
        "laptop", "to_meet", "department", "out_time", "entered_by",
        "vehicle_number", "created_at", "photo_mime_type", "photo_number",
        "photo_folder_name",
    },
    "Bookings": {
        "id", "booking_time", "booked_by_email", "host_name", "host_department",
        "visitor_mobile", "visitor_name", "purpose", "status", "company",
        "vehicle_number", "created_at", "updated_at",
    },
}

HEADER_ALIASES = {
    "Visitors": {
        "tomeet": "to_meet",
        "dept": "department",
        "security_id": "entered_by",
    },
    "Bookings": {
        "time": "booking_time",
        "faculty_email": "booked_by_email",
        "faculty_name": "host_name",
        "department": "host_department",
        "mobile": "visitor_mobile",
        "name": "visitor_name",
    },
}

VISITOR_PHOTO_REFERENCE_COLUMNS = {"photo_url", "photo_file_id"}
OPTIONAL_RECORD_COLUMNS = {
    "Visitors": {"photo_url", "photo_file_id"},
}


class SheetsConfigurationError(RuntimeError):
    pass


class SheetsStore:
    def __init__(self):
        self._lock = threading.RLock()
        self._client = None
        self._spreadsheets = {}

    def _open_spreadsheet(self, worksheet_name):
        if worksheet_name == "Access":
            spreadsheet_id = os.getenv("GOOGLE_ACCESS_SHEET_ID")
        elif worksheet_name in ("Visitors", "Bookings"):
            spreadsheet_id = os.getenv("GOOGLE_DATA_SHEET_ID")
        else:
            raise SheetsConfigurationError(
                "Unknown worksheet '{}'.".format(worksheet_name)
            )

        if not spreadsheet_id:
            raise SheetsConfigurationError(
                "Google service-account credentials and the spreadsheet ID for "
                "'{}' must be configured.".format(worksheet_name)
            )

        if self._client is None:
            source_kind, source = resolve_service_account(
                [
                    ("GOOGLE_SERVICE_ACCOUNT_JSON", "json"),
                    ("GOOGLE_SERVICE_ACCOUNT_FILE", "file"),
                    ("GOOGLE_APPLICATION_CREDENTIALS", "file"),
                ],
                SheetsConfigurationError,
                "Google service-account credentials and the spreadsheet ID for "
                "'{}' must be configured.".format(worksheet_name),
            )
            if source_kind == "info":
                self._client = gspread.service_account_from_dict(source)
            else:
                if not os.path.isfile(source):
                    raise SheetsConfigurationError(
                        "The configured Google service-account file does not exist."
                    )
                self._client = gspread.service_account(filename=source)
        if spreadsheet_id not in self._spreadsheets:
            try:
                self._spreadsheets[spreadsheet_id] = self._client.open_by_key(
                    spreadsheet_id
                )
            except PermissionError as error:
                raise SheetsConfigurationError(
                    "The service account cannot access the configured '{}' "
                    "spreadsheet. Verify its ID and sharing permissions.".format(
                        worksheet_name
                    )
                ) from error
        return self._spreadsheets[spreadsheet_id]

    @staticmethod
    def _canonical_headers(worksheet_name, headers):
        aliases = HEADER_ALIASES.get(worksheet_name, {})
        normalized_headers = [
            str(header or "").strip().lower().replace(" ", "_")
            for header in headers
        ]
        has_photo_file_id = "photo_file_id" in normalized_headers
        normalized = []
        for key in normalized_headers:
            if worksheet_name == "Access" and key == "dept":
                key = "department"
            elif worksheet_name == "Visitors" and key == "photourl":
                key = "photo_url" if has_photo_file_id else "photo_file_id"
            elif (
                worksheet_name == "Visitors"
                and key == "photo_url"
                and not has_photo_file_id
            ):
                key = "photo_file_id"
            normalized.append(aliases.get(key, key))
        populated = [header for header in normalized if header]
        if len(populated) != len(set(populated)):
            raise SheetsConfigurationError(
                "Worksheet '{}' contains duplicate column headers.".format(
                    worksheet_name
                )
            )
        return normalized

    def get_records(self, worksheet_name):
        with self._lock:
            worksheet = self._open_spreadsheet(worksheet_name).worksheet(
                worksheet_name
            )
            values = worksheet.get_all_values()
            if not values:
                raise SheetsConfigurationError(
                    "Worksheet '{}' has no header row.".format(worksheet_name)
                )
            headers = values[0]
            if worksheet_name == "Access":
                record_headers = self._canonical_headers(worksheet_name, headers)
                missing = ACCESS_COLUMNS.difference(record_headers)
            else:
                record_headers = self._canonical_headers(worksheet_name, headers)
                missing = REQUIRED_COLUMNS[worksheet_name].difference(record_headers)
                if worksheet_name == "Visitors" and not (
                    set(record_headers) & VISITOR_PHOTO_REFERENCE_COLUMNS
                ):
                    missing.add("photoURL or photo_file_id")
            if missing:
                raise SheetsConfigurationError(
                    "Worksheet '{}' is missing columns: {}.".format(
                        worksheet_name, ", ".join(sorted(missing))
                    )
                )
            return [
                {
                    header: row[index] if index < len(row) else ""
                    for index, header in enumerate(record_headers)
                }
                for row in values[1:]
                if any(str(value).strip() for value in row)
            ]

    def append_record(self, worksheet_name, record):
        with self._lock:
            worksheet = self._open_spreadsheet(worksheet_name).worksheet(
                worksheet_name
            )
            headers = worksheet.row_values(1)
            if not headers:
                raise SheetsConfigurationError(
                    "Worksheet '{}' has no header row.".format(worksheet_name)
                )
            canonical_headers = self._canonical_headers(worksheet_name, headers)
            optional_columns = OPTIONAL_RECORD_COLUMNS.get(worksheet_name, set())
            missing = set(record).difference(set(canonical_headers) | optional_columns)
            if worksheet_name == "Visitors" and not (
                set(canonical_headers) & VISITOR_PHOTO_REFERENCE_COLUMNS
            ):
                missing.add("photoURL or photo_file_id")
            if missing:
                raise SheetsConfigurationError(
                    "Worksheet '{}' is missing columns: {}.".format(
                        worksheet_name, ", ".join(sorted(missing))
                    )
                )
            values = [record.get(header, "") for header in canonical_headers]
            worksheet.append_row(values, value_input_option="RAW")

    def update_record(self, worksheet_name, key, key_value, updates):
        with self._lock:
            worksheet = self._open_spreadsheet(worksheet_name).worksheet(
                worksheet_name
            )
            values = worksheet.get_all_values()
            if not values:
                raise SheetsConfigurationError(
                    "Worksheet '{}' has no header row.".format(worksheet_name)
                )

            headers = values[0]
            canonical_headers = self._canonical_headers(worksheet_name, headers)
            if key not in canonical_headers:
                raise SheetsConfigurationError(
                    "Worksheet '{}' is missing the '{}' column.".format(
                        worksheet_name, key
                    )
                )
            optional_columns = OPTIONAL_RECORD_COLUMNS.get(worksheet_name, set())
            missing = set(updates).difference(set(canonical_headers) | optional_columns)
            if missing:
                raise SheetsConfigurationError(
                    "Worksheet '{}' is missing columns: {}.".format(
                        worksheet_name, ", ".join(sorted(missing))
                    )
                )

            key_column = canonical_headers.index(key)
            matching_rows = [
                index
                for index, row in enumerate(values[1:], start=2)
                if key_column < len(row)
                and str(row[key_column]).strip() == str(key_value).strip()
            ]
            if len(matching_rows) != 1:
                return False

            row_number = matching_rows[0]
            current = values[row_number - 1]
            updated_values = [
                current[index] if index < len(current) else ""
                for index in range(len(headers))
            ]
            for header, value in updates.items():
                if header in canonical_headers:
                    updated_values[canonical_headers.index(header)] = value
            end_column = gspread.utils.rowcol_to_a1(row_number, len(headers))
            start_column = gspread.utils.rowcol_to_a1(row_number, 1)
            worksheet.update(
                "{}:{}".format(start_column, end_column),
                [updated_values],
                value_input_option="RAW",
            )
            return True

    def locked(self):
        return self._lock


_store = None
_store_lock = threading.Lock()


def get_sheets_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = SheetsStore()
        return _store
