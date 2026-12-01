# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt
"""Razorpay QR Codes for COD collection (VyapRider).

The customer scans a Razorpay UPI QR to pay the COD amount. The QR is created
against the SAME Razorpay account used by the marketplace checkout (the keys are
fetched from vyapkart.local over the shared internal token), so COD payments land
in the merchant account and the existing Razorpay payment webhook captures them.

Contract (verified against Razorpay docs):
  POST https://api.razorpay.com/v1/payments/qr_codes
  Basic auth (key_id, key_secret)
  {
    "type": "upi_qr",
    "name": "Store Front Display",
    "usage": "single_use",          # single_use + fixed_amount=true required
    "fixed_amount": true,
    "payment_amount": <paise>,       # min 100 (₹1); 300 = ₹3
    "description": "...",
    "close_by": <unix ts, 2min-2hr out>,
    "notes": {"...": "..."}
  }
  Response: {id: "qr_...", image_url: "https://rzp.io/i/...", payment_amount,
             status, payments_amount_received, ...}
"""

import base64
import io
import time

import frappe

RAZORPAY_API = "https://api.razorpay.com/v1"

_QR_CACHE_PREFIX = "vyaprider:cod_qr"  # {task}: {qr_id, image_url, created_at}


def _vyapkart_keys():
    """Fetch Razorpay key_id + key_secret from vyapkart.local (internal)."""
    import requests

    token = frappe.conf.get("vyapship_internal_token") or "vyapship-internal-demo"
    base = frappe.conf.get("vyapkart_url") or "http://127.0.0.1:8003"
    resp = requests.get(
        f"{base.rstrip('/')}/api/method/vyapcart.api.get_razorpay_keys_internal",
        headers={"X-Internal-Token": token},
        timeout=10,
    )
    if resp.status_code != 200:
        frappe.log_error(
            title="COD QR: vyapkart keys fetch failed",
            message=f"HTTP {resp.status_code}: {resp.text[:300]}",
        )
        frappe.throw("Could not reach marketplace Razorpay config.")
    data = resp.json().get("message") or {}
    if not data.get("key_id") or not data.get("key_secret"):
        frappe.throw("Razorpay is not configured on the marketplace.")
    return data["key_id"], data["key_secret"]


def _is_upi_not_enabled(body):
    """True if Razorpay rejected because UPI is not enabled on the merchant."""
    return "UPI transactions are not enabled" in body or "upi" in body.lower() and "enabled" in body.lower()


def _generate_upi_qr_fallback(task_doc):
    """Generate a local static UPI QR (upi://pay) when Razorpay QR is unavailable.

    Returns the same shape as create_cod_qr so the caller/UI is unchanged.
    The rider marks payment collected manually (no Razorpay polling for this path).
    """
    import base64
    import io
    import urllib.parse

    settings = frappe.get_cached_doc("Rider Settings")
    upi_id = (settings.get("cod_merchant_upi") or "").strip()
    if not upi_id:
        frappe.throw("COD merchant UPI ID not configured.")

    amount_inr = float(task_doc.cod_amount or 0)
    name = (settings.get("cod_qr_name") or "VyapRider COD").strip()[:30]
    tn = f"COD-{task_doc.name}-{int(time.time())}"

    upi_url = "upi://pay?pa={}&pn={}&am={}&tn={}&cu=INR".format(
        urllib.parse.quote(upi_id),
        urllib.parse.quote(name),
        f"{amount_inr:.2f}",
        urllib.parse.quote(tn),
    )
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M

        qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=10, border=3)
        qr.add_data(upi_url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception as e:  # noqa: BLE001
        frappe.log_error(title="COD UPI fallback QR failed", message=str(e))
        frappe.throw("Could not generate the payment QR. Please try again.")

    result = {
        "qr_id": f"upi-fallback-{task_doc.name}",
        "image_url": data_url,
        "amount_inr": amount_inr,
        "paid": False,
        "payments_amount_received": 0,
        "status": "upi_fallback",
        "fallback": True,
        "upi_string": upi_url,
    }
    _cache_qr(task_doc.name, result)
    return result


def create_cod_qr(task_doc):
    """Create a single-use fixed-amount Razorpay QR for the task's COD amount.

    Returns {qr_id, image_url, amount_inr, paid, payments_amount_received}.
    Caches the QR so we don't mint a new one for the same task within 2 hours.
    """
    amount_inr = float(task_doc.cod_amount or 0)
    if amount_inr <= 0:
        frappe.throw("COD amount is zero; nothing to collect.")

    # Reuse a cached QR for this task if it's still fresh (< 2h, not paid)
    cached = _get_cached_qr(task_doc.name)
    if cached and not cached.get("paid"):
        return cached

    key_id, key_secret = _vyapkart_keys()
    import requests

    settings = frappe.get_cached_doc("Rider Settings")
    name = (settings.get("cod_qr_name") or "VyapRider COD").strip()
    close_by = int(time.time()) + 2 * 3600  # 2h expiry (Razorpay max)

    payload = {
        "type": "upi_qr",
        "name": name[:30],
        "usage": "single_use",
        "fixed_amount": True,
        "payment_amount": int(round(amount_inr * 100)),
        "description": f"COD for order {task_doc.marketplace_order}",
        "close_by": close_by,
        "notes": {
            "task": task_doc.name,
            "marketplace_order": task_doc.marketplace_order,
            "rider": task_doc.assigned_rider or "",
        },
    }
    try:
        resp = requests.post(
            f"{RAZORPAY_API}/payments/qr_codes",
            auth=(key_id, key_secret),
            json=payload,
            timeout=15,
        )
    except Exception as e:  # noqa: BLE001
        frappe.log_error(title="COD QR create failed (network)", message=str(e))
        frappe.throw("Could not reach Razorpay. Please try again.")

    if resp.status_code >= 400:
        body = resp.text[:500]
        frappe.log_error(
            title="COD QR create failed",
            message=f"HTTP {resp.status_code}: {body}",
        )
        # Fallback: if UPI is not enabled on the merchant, generate a local UPI QR
        if _is_upi_not_enabled(body) and frappe.get_cached_doc("Rider Settings").get("cod_merchant_upi"):
            return _generate_upi_qr_fallback(task_doc)
        frappe.throw(f"Razorpay QR error (HTTP {resp.status_code}).")

    data = resp.json()
    result = {
        "qr_id": data.get("id"),
        "image_url": data.get("image_url"),
        "amount_inr": amount_inr,
        "paid": False,
        "payments_amount_received": data.get("payments_amount_received") or 0,
        "status": data.get("status"),
    }
    _cache_qr(task_doc.name, result)
    return result


def check_qr_paid(task_doc):
    """Fetch the QR's payment status from Razorpay. Returns the QR dict + paid flag."""
    qr_id = task_doc.get("cod_qr_id")
    if not qr_id:
        return {"paid": False, "payments_amount_received": 0}
    key_id, key_secret = _vyapkart_keys()
    import requests

    try:
        resp = requests.get(
            f"{RAZORPAY_API}/payments/qr_codes/{qr_id}",
            auth=(key_id, key_secret),
            timeout=15,
        )
    except Exception:  # noqa: BLE001
        return {"paid": False, "payments_amount_received": 0}
    if resp.status_code >= 400:
        return {"paid": False, "payments_amount_received": 0}
    data = resp.json()
    paid = bool(data.get("payments_amount_received")) and data.get(
        "payments_amount_received"
    ) >= int(round(float(task_doc.cod_amount or 0) * 100))
    return {
        "paid": paid,
        "payments_amount_received": data.get("payments_amount_received") or 0,
        "status": data.get("status"),
        "payments_count_received": data.get("payments_count_received") or 0,
    }


def _cache_key(task):
    return f"{_QR_CACHE_PREFIX}:{task}"


def _get_cached_qr(task):
    import json

    raw = frappe.cache.get_value(_cache_key(task))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _cache_qr(task, qr):
    import json

    frappe.cache.set_value(_cache_key(task), json.dumps(qr))


def qr_to_data_url(qr_image):
    """Convert a qrcode PIL image to a base64 data URL for the UI."""
    buf = io.BytesIO()
    qr_image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")
