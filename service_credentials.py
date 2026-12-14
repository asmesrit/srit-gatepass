import base64
import binascii
import json
import os


def _parse_service_account_json(raw_value, env_name, error_cls):
    """Parse a raw JSON or base64-encoded JSON service account payload."""
    text = raw_value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text, strict=False)
        except json.JSONDecodeError as error:
            raise error_cls(
                f"{env_name} does not contain valid JSON service-account credentials."
            ) from error
    else:
        try:
            decoded = base64.b64decode(text, validate=True).decode("utf-8")
            parsed = json.loads(decoded, strict=False)
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise error_cls(
                f"{env_name} must be valid JSON or base64-encoded JSON."
            ) from error

    if not isinstance(parsed, dict):
        raise error_cls(
            f"{env_name} must decode to a JSON object with service-account credentials."
        )
    if isinstance(parsed.get("private_key"), str) and "\\n" in parsed["private_key"]:
        parsed["private_key"] = parsed["private_key"].replace("\\n", "\n")
    return parsed


def resolve_service_account(candidates, error_cls, missing_message):
    """Resolve service-account credentials from JSON env vars or file paths.

    Each item in `candidates` is `(env_name, kind)` where `kind` is `'json'` or `'file'`.
    Returns `('info', dict)` or `('file', path_str)`.
    """
    for env_name, kind in candidates:
        value = os.getenv(env_name, "").strip()
        if not value:
            continue
        if kind == "json" or value.startswith("{"):
            return "info", _parse_service_account_json(value, env_name, error_cls)
        return "file", value
    raise error_cls(missing_message)
