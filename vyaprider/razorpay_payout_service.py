# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt
"""Razorpay Payouts service for the VyapRider app.

Disburses rider earnings to their registered bank account via the Razorpay
Payouts (Composite) API. Reads configuration from `Rider Settings`.

Composite payout contract (verified from Razorpay docs):
  POST https://api.razorpay.com/v1/payouts
  Basic auth (key_id, key_secret)
  X-Payout-Idempotency: <uuid>
  {
    "account_number": "<RazorpayX current account>",
    "amount": <paise>,
    "currency": "INR",
    "mode": "IMPS|NEFT|RTGS",
    "purpose": "payout|salary|vendor bill|refund|cashback",
    "fund_account": {
      "account_type": "bank_account",
      "bank_account": {"name": ..., "ifsc": ..., "account_number": ...},
      "contact": {"name": ..., "email": ..., "contact": ..., "type": "vendor", "reference_id": ...}
    },
    "queue_if_low_balance": true,
    "reference_id": ...,
    "narration": ...
  }
"""

import uuid

import frappe
from frappe.utils import get_datetime

# RazorpayX requires allowlisted IPs + an idempotency key (a unique value per
# payout request — reusing the same key on a retry won't double-disburse).


def _get_settings():
    return frappe.get_cached_doc("Rider Settings")


def _get_razorpay_auth():
    """Return (key_id, key_secret) from Rider Settings, decrypting the secret."""
    settings = _get_settings()
    key_id = (settings.get("razorpay_key_id") or "").strip()
    # Password fields read back masked — decrypt properly.
    key_secret = frappe.utils.password.get_decrypted_password(
        "Rider Settings", "Rider Settings", "razorpay_key_secret"
    )
    return key_id, key_secret


def is_enabled():
    return bool(_get_settings().get("razorpay_payouts_enabled"))


def is_test_mode():
    return bool(_get_settings().get("razorpay_payouts_test_mode"))


def process_payout(payout_doc):
    """Disburse a Rider Payout via Razorpay. Returns (success, detail, payout_id).

    In test mode the request is logged (no real disbursement) so the flow can be
    developed end-to-end before real RazorpayX credentials exist.
    """
    settings = _get_settings()

    if not is_enabled():
        return False, "Razorpay payouts are not enabled in Rider Settings.", None

    if is_test_mode():
        frappe.log_error(
            title="Razorpay Payout (TEST MODE)",
            message=(
                f"Would pay ₹{payout_doc.amount} to rider {payout_doc.rider} "
                f"({payout_doc.rider_name}) — account {payout_doc.rider_account_number} "
                f"IFSC {payout_doc.rider_ifsc}. No real disbursement in test mode."
            ),
        )
        return True, "Payout processed (test mode — logged, not disbursed).", "TEST-PAYOUT"

    key_id, key_secret = _get_razorpay_auth()
    if not key_id or not key_secret:
        return False, "Razorpay key_id/key_secret not configured in Rider Settings.", None

    account_number = (settings.get("razorpay_x_account_number") or "").strip()
    if not account_number:
        return False, "Razorpay X account number not configured in Rider Settings.", None

    if not payout_doc.rider_account_number or not payout_doc.rider_ifsc:
        return False, "Rider has no registered bank account (add account number + IFSC in profile).", None

    amount_paise = int(round(float(payout_doc.amount or 0) * 100))
    if amount_paise < 100:
        return False, "Minimum payout amount is ₹1.", None

    mode = settings.get("razorpay_payout_mode") or "IMPS"
    purpose = settings.get("razorpay_payout_purpose") or "payout"

    import requests

    payload = {
        "account_number": account_number,
        "amount": amount_paise,
        "currency": "INR",
        "mode": mode,
        "purpose": purpose,
        "fund_account": {
            "account_type": "bank_account",
            "bank_account": {
                "name": payout_doc.rider_account_holder or payout_doc.rider_name,
                "ifsc": payout_doc.rider_ifsc,
                "account_number": payout_doc.rider_account_number,
            },
            "contact": {
                "name": payout_doc.rider_account_holder or payout_doc.rider_name,
                "email": payout_doc.rider_email or "",
                "contact": payout_doc.rider_phone or "",
                "type": "vendor",
                "reference_id": payout_doc.rider,
            },
        },
        "queue_if_low_balance": True,
        "reference_id": payout_doc.name,
        "narration": f"Rider payout {payout_doc.name} - {payout_doc.rider_name}",
    }

    headers = {
        "Content-Type": "application/json",
        "X-Payout-Idempotency": str(uuid.uuid4()),
    }
    try:
        resp = requests.post(
            "https://api.razorpay.com/v1/payouts",
            json=payload,
            auth=(key_id, key_secret),
            headers=headers,
            timeout=20,
        )
    except Exception as e:  # noqa: BLE001
        frappe.log_error(
            title="Razorpay payout request failed (network)",
            message=f"{payout_doc.name}: {e}",
        )
        return False, f"Network error contacting Razorpay: {e}", None

    if resp.status_code >= 400:
        body = resp.text[:500]
        frappe.log_error(
            title="Razorpay payout failed",
            message=f"{payout_doc.name} HTTP {resp.status_code}: {body}",
        )
        return False, f"Razorpay rejected the payout (HTTP {resp.status_code}): {body}", None

    data = resp.json()
    payout_id = data.get("id")
    frappe.log_error(
        title="Razorpay payout created",
        message=f"{payout_doc.name} -> {payout_id} ({data.get('status')})",
    )
    return True, "Payout submitted to Razorpay.", payout_id


def payout_status(payout_id):
    """Query the current status of a Razorpay payout. Returns a dict or None."""
    if not payout_id or payout_id.startswith("TEST-"):
        return None
    key_id, key_secret = _get_razorpay_auth()
    import requests

    try:
        resp = requests.get(
            f"https://api.razorpay.com/v1/payouts/{payout_id}",
            auth=(key_id, key_secret),
            timeout=20,
        )
        if resp.status_code >= 400:
            return None
        data = resp.json()
        return {
            "id": data.get("id"),
            "status": data.get("status"),
            "amount": data.get("amount"),
            "utr": data.get("utr"),
            "mode": data.get("mode"),
        }
    except Exception:  # noqa: BLE001
        return None
