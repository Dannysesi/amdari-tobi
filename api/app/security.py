from __future__ import annotations

import hashlib
import hmac
import re
import time

MAX_SIGNATURE_AGE_SECONDS = 300

_PHONE_MASK_RE = re.compile(r"\+?\d[\d\s\-()]{6,}\d")


def compute_signature(secret: str, timestamp: str, raw_body: bytes) -> str:
    payload = timestamp.encode("utf-8") + b"." + raw_body
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def verify_signed_request(
    *,
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    raw_body: bytes,
    now_ts: float | None = None,
) -> tuple[bool, str]:
    if not secret:
        return False, "Signing secret not configured"
    if not timestamp_header or not signature_header:
        return False, "Missing signature headers"
    try:
        ts = int(timestamp_header.strip())
    except ValueError:
        return False, "Invalid timestamp header"

    current = time.time() if now_ts is None else now_ts
    if abs(current - ts) > MAX_SIGNATURE_AGE_SECONDS:
        return False, "Signature timestamp expired"

    expected = compute_signature(secret, timestamp_header.strip(), raw_body)
    provided = signature_header.strip().lower()
    if not hmac.compare_digest(expected, provided):
        return False, "Invalid signature"
    return True, "ok"


def verify_internal_api_key(expected_key: str, provided_key: str | None) -> bool:
    if not expected_key or not provided_key:
        return False
    return hmac.compare_digest(expected_key, provided_key)


def mask_phone(phone: str | None) -> str:
    if not phone:
        return ""
    cleaned = phone.strip()
    if len(cleaned) <= 4:
        return "****"
    prefix = cleaned[:3] if cleaned.startswith("+") else cleaned[:2]
    suffix = cleaned[-4:]
    stars = "*" * max(2, len(cleaned) - len(prefix) - len(suffix))
    return f"{prefix}{stars}{suffix}"


def redact_phones_in_text(text: str) -> str:
    return _PHONE_MASK_RE.sub(lambda m: mask_phone(m.group(0)), text)
