# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt
"""OTP service for the VyapRider rider app.

Mirrors vyapkart's `otp_service.py` (the proven OTP-login pattern) so the rider
app behaves identically: OTP cached in frappe.cache with manual expiry (the
Frappe 16.61 TTL bug is worked around by storing a JSON blob with expires_at),
test-mode returns the OTP so the UI can auto-fill it during development.
"""

import random

import frappe

_OTP_CACHE_PREFIX = "vyaprider:otp"
_OTP_SENT_PREFIX = "vyaprider:otp_sent"


def _get_settings():
    """Return the Rider Settings single as a dict (never None)."""
    return frappe.get_cached_doc("Rider Settings")


def normalize_phone(phone):
    """Normalize an Indian mobile to a bare 10-digit string. None if invalid."""
    import re

    digits = re.sub(r"\D", "", (phone or "").strip())
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    if re.fullmatch(r"[6-9]\d{9}", digits):
        return digits
    return None


def _otp_cache_key(phone):
    return f"{_OTP_CACHE_PREFIX}:{phone}"


def _sent_cache_key(phone):
    return f"{_OTP_SENT_PREFIX}:{phone}"


def _now():
    import time

    return time.time()


def generate_otp(phone, length=None):
    """Generate + cache an OTP. Returns (otp, expiry_seconds).

    NOTE: frappe.cache.set_value with a TTL is BROKEN in Frappe 16.61 (keys are
    stored under a `user:<ttl>:`-prefixed key and never readable). So we store a
    JSON blob WITHOUT a TTL and enforce expiry via expires_at ourselves.
    """
    import json

    settings = _get_settings()
    length = int(length or settings.get("otp_length") or 6)
    expiry_minutes = int(settings.get("otp_expiry_minutes") or 5)
    otp = "".join([str(random.randint(0, 9)) for _ in range(length)])
    blob = json.dumps({"otp": otp, "expires_at": _now() + expiry_minutes * 60, "attempts": 0})
    frappe.cache.set_value(_otp_cache_key(phone), blob)
    return otp, expiry_minutes * 60


def verify_otp(phone, otp, consume=True):
    """Verify a submitted OTP. True if valid (one-time use, expiry, max attempts)."""
    import json

    settings = _get_settings()
    max_attempts = int(settings.get("max_attempts") or 5)
    key = _otp_cache_key(phone)
    raw = frappe.cache.get_value(key)

    if not raw:
        return False
    try:
        blob = json.loads(raw)
    except (TypeError, ValueError):
        return False

    if _now() > float(blob.get("expires_at", 0)):
        frappe.cache.delete_value(key)
        return False

    if str(otp).strip() == str(blob.get("otp")):
        if consume:
            frappe.cache.delete_value(key)
        return True

    attempts = int(blob.get("attempts") or 0) + 1
    blob["attempts"] = attempts
    frappe.cache.set_value(key, json.dumps(blob))
    if attempts >= max_attempts:
        frappe.cache.delete_value(key)
    return False


def can_resend(phone):
    """True when the resend cooldown has elapsed."""
    settings = _get_settings()
    cooldown = int(settings.get("resend_cooldown_seconds") or 30)
    last_sent = frappe.cache.get_value(_sent_cache_key(phone))
    if not last_sent:
        return True
    try:
        return (_now() - float(last_sent)) >= cooldown
    except (TypeError, ValueError):
        return True


def mark_sent(phone):
    """Record that an OTP was just sent (for resend cooldown)."""
    frappe.cache.set_value(_sent_cache_key(phone), str(_now()))


def send_otp_sms(phone, otp):
    """Send the OTP SMS via the provider, or log it in test mode."""
    settings = _get_settings()
    template = settings.get("otp_template") or "Your VyapRider OTP is {otp}. It is valid for {minutes} minutes."
    minutes = int(settings.get("otp_expiry_minutes") or 5)
    message = template.replace("{otp}", otp).replace("{minutes}", str(minutes))

    test_mode = bool(settings.get("test_mode"))
    if test_mode:
        frappe.log_error(
            title="VyapRider OTP (TEST MODE)",
            message=f"OTP for {phone}: {otp} — SMS: {message}",
        )
        return {"sent": True, "test": True, "message": "OTP generated (test mode, see server log)."}

    api_key = (settings.get("api_key") or "").strip()
    base_url = (settings.get("base_url") or "").strip()
    sender_id = (settings.get("sender_id") or "").strip()
    if not api_key or not base_url or not sender_id:
        return {
            "sent": False,
            "test": False,
            "message": "SMS provider not configured. Fill Rider Settings (API key, base URL, sender ID) or enable Test Mode.",
        }

    import json

    import requests

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    payload = {
        "to": phone,
        "from": sender_id,
        "message": message,
        "sender_id": sender_id,
    }
    try:
        resp = requests.post(base_url, json=payload, headers=headers, timeout=10)
        resp.raise_for_status()
        return {"sent": True, "test": False, "message": "OTP sent."}
    except Exception as e:  # noqa: BLE001
        frappe.log_error(title="VyapRider OTP send failed", message=f"{phone}: {e}")
        return {"sent": False, "test": False, "message": f"Failed to send SMS: {e}"}
