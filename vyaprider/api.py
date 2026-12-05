# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt
"""Public API for the VyapRider rider app.

OTP-only login (no password), rider profile, and delivery-task lifecycle.
All rider-facing methods are login-required; the OTP methods are allow_guest.
"""

import frappe
from frappe import _

from . import otp_service


# ---------------------------------------------------------------- OTP login
@frappe.whitelist(allow_guest=True)
def send_otp(phone):
    """Send a one-time password to a rider phone. Returns {sent, test, test_otp?}."""
    phone = otp_service.normalize_phone(phone)
    if not phone:
        frappe.throw(_("Enter a valid Indian mobile number"), frappe.ValidationError)

    if not otp_service.can_resend(phone):
        frappe.throw(_("Please wait before requesting another OTP"), frappe.ValidationError)

    otp, _expiry = otp_service.generate_otp(phone)
    otp_service.mark_sent(phone)
    result = otp_service.send_otp_sms(phone, otp)

    payload = {"sent": result["sent"], "test": result["test"], "message": result["message"]}
    # In test mode, return the OTP so the UI can auto-fill it (never in production).
    if result.get("test"):
        payload["test_otp"] = otp
    return payload


@frappe.whitelist(allow_guest=True)
def verify_otp_login(phone, otp):
    """Verify an OTP and log the rider in. Creates the User + Rider on first login."""
    phone = otp_service.normalize_phone(phone)
    if not phone:
        frappe.throw(_("Enter a valid Indian mobile number"), frappe.ValidationError)

    if not otp_service.verify_otp(phone, otp):
        frappe.throw(_("Invalid or expired OTP"), frappe.ValidationError)

    # Resolve an existing rider user by the phone, or create one on first login.
    user_email = frappe.db.get_value("Rider", {"phone": phone}, "user")
    if not user_email:
        user_email = frappe.db.get_value("User", {"mobile_no": phone}, "email")
    if not user_email:
        user_email = _create_otp_user(phone)

    # Auto-login (sets the sid cookie).
    frappe.local.login_manager.login_as(user_email)
    rider = frappe.db.get_value("Rider", {"user": user_email}, "name")
    frappe.local.response.message = {"email": user_email, "rider": rider, "phone": phone}
    return {"email": user_email, "rider": rider, "phone": phone}


def _create_otp_user(normalized_phone):
    """Create a User + Rider for a phone-OTP login. NEVER grants anything but Rider."""
    import secrets

    email = f"rider{normalized_phone}@vyaprider.local"
    full_name = f"Rider {normalized_phone[-4:]}"

    user = frappe.new_doc("User")
    user.email = email
    user.first_name = full_name
    user.enabled = 1
    user.send_welcome_email = 0
    user.user_type = "Website User"
    user.mobile_no = normalized_phone
    user.append("roles", {"role": "Rider"})
    # No password — this account is OTP-only. Generate a random unguessable one
    # so the User is valid, but login is only ever via OTP.
    user.new_password = secrets.token_urlsafe(24)
    user.flags.ignore_permissions = True
    user.save(ignore_permissions=True)

    if not frappe.db.exists("Rider", {"phone": normalized_phone}):
        rider = frappe.new_doc("Rider")
        rider.rider_name = full_name
        rider.phone = normalized_phone
        rider.user = email
        rider.status = "Available"
        rider.flags.ignore_permissions = True
        rider.save(ignore_permissions=True)

    frappe.db.commit()
    return email


@frappe.whitelist()
def logout():
    """Log the rider out."""
    frappe.local.login_manager.logout()
    return {"ok": True}


@frappe.whitelist()
def otp_login_status():
    """Return whether the current session is a logged-in rider."""
    user = frappe.session.user
    if user == "Guest" or not user:
        return {"logged_in": False, "user": None, "rider": None}
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    return {"logged_in": bool(rider), "user": user, "rider": rider}


# ------------------------------------------------------------- Rider profile
@frappe.whitelist()
def get_rider_profile():
    """Return the current rider's profile (or None)."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        return None
    doc = frappe.get_doc("Rider", rider)
    return {
        "name": doc.name,
        "rider_name": doc.rider_name,
        "phone": doc.phone,
        "email": doc.email,
        "status": doc.status,
        "vehicle_type": doc.vehicle_type,
        "vehicle_number": doc.vehicle_number,
        "is_online": bool(doc.is_online),
        "current_location": doc.current_location,
        "rating": doc.rating,
        "total_deliveries": doc.total_deliveries,
        "today_deliveries": doc.today_deliveries,
        "earnings": doc.earnings,
        "profile_image": doc.profile_image,
        "aadhaar_number": doc.aadhaar_number,
        "account_holder": doc.account_holder,
        "bank_name": doc.bank_name,
        "account_number": doc.account_number,
        "ifsc_code": doc.ifsc_code,
        "upi_id": doc.upi_id,
        "preferred_language": doc.preferred_language,
        "notifications_enabled": bool(doc.notifications_enabled),
        "accept_orders": bool(doc.accept_orders),
        "razorpay_payouts_enabled": bool(frappe.get_cached_value("Rider Settings", "Rider Settings", "razorpay_payouts_enabled")),
    }


@frappe.whitelist()
def update_rider_profile(**kwargs):
    """Update the current rider's editable profile fields + preferences."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        frappe.throw(_("Rider profile not found"), frappe.ValidationError)
    doc = frappe.get_doc("Rider", rider)
    editable = (
        "rider_name", "email", "phone", "vehicle_type", "vehicle_number",
        "current_location", "is_online", "status",
        "aadhaar_number", "account_holder", "bank_name", "account_number",
        "ifsc_code", "upi_id", "preferred_language", "notifications_enabled",
        "accept_orders", "profile_image",
    )
    for field in editable:
        if field in kwargs:
            doc.set(field, kwargs[field])
    # Sync name/email to the linked User
    if doc.user:
        udoc = frappe.get_doc("User", doc.user)
        if kwargs.get("rider_name") and kwargs["rider_name"] != udoc.first_name:
            udoc.first_name = kwargs["rider_name"]
        if kwargs.get("email") and kwargs["email"] != udoc.email:
            udoc.email = kwargs["email"]
        if kwargs.get("phone"):
            udoc.mobile_no = doc.phone
        udoc.flags.ignore_permissions = True
        udoc.save(ignore_permissions=True)
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True, "status": doc.status}


@frappe.whitelist()
def upload_profile_image(filedata=None, file_url=None):
    """Attach a profile photo to the current rider (compressed, storage-agnostic)."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        frappe.throw(_("Rider profile not found"), frappe.ValidationError)
    # Prefer the vyapcart storage service if available (compression + pluggable
    # backend); fall back to a plain URL attach if the app is not installed.
    try:
        from vyapcart.storage_service import get_file_bytes_from_upload, upload_image
        file_bytes, filename, content_type = get_file_bytes_from_upload(filedata, file_url)
        # Attach the File record to the Rider doc so cleanup never deletes it.
        url = upload_image(file_bytes, filename, content_type, subfolder="rider_image", dt="Rider", dn=rider)
    except Exception:
        if not file_url:
            frappe.throw(_("Provide filedata or file_url."))
        url = file_url
    doc = frappe.get_doc("Rider", rider)
    doc.profile_image = url
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True, "profile_image": url}


# ------------------------------------------------------------- Payouts
@frappe.whitelist()
def get_payouts():
    """Return the current rider's payout history."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        return []
    return frappe.get_all(
        "Rider Payout",
        filters={"rider": rider},
        fields=["name", "amount", "status", "payout_date", "payment_method",
                "reference_id", "creation", "total_earnings", "balance_after",
                "razorpay_payout_id", "rider_account_number", "rider_ifsc",
                "rider_bank_name", "rider_upi", "notes"],
        order_by="creation desc",
    )


@frappe.whitelist()
def request_payout(amount, payment_method=None):
    """Request a payout against the rider's available earnings."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        frappe.throw(_("Rider profile not found"), frappe.ValidationError)
    try:
        amount = float(amount or 0)
    except (TypeError, ValueError):
        frappe.throw(_("Invalid amount"), frappe.ValidationError)
    if amount <= 0:
        frappe.throw(_("Enter an amount greater than zero"), frappe.ValidationError)
    earnings = frappe.db.get_value("Rider", rider, "earnings") or 0
    if amount > earnings:
        frappe.throw(
            _("Requested ₹{} exceeds available earnings ₹{}").format(amount, earnings),
            frappe.ValidationError,
        )
    doc = frappe.get_doc({
        "doctype": "Rider Payout",
        "rider": rider,
        "amount": amount,
        "status": "Pending",
        "payment_method": payment_method or "Bank Transfer",
    })
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    frappe.db.commit()

    # If Razorpay payouts are enabled, auto-process the payout to the rider's bank.
    payout_result = {"processed": False, "status": doc.status, "detail": "", "payout_id": doc.razorpay_payout_id}
    try:
        from vyaprider.razorpay_payout_service import is_enabled

        if is_enabled():
            success, detail, payout_id = doc.process_razorpay()
            payout_result = {
                "processed": True,
                "status": "Processing" if success else "Rejected",
                "detail": detail,
                "payout_id": payout_id,
            }
            frappe.db.commit()
    except Exception as e:  # noqa: BLE001
        frappe.log_error(title="Razorpay payout auto-process failed", message=str(e))
        payout_result = {"processed": False, "status": doc.status, "detail": str(e), "payout_id": None}

    return {
        "ok": True,
        "payout": doc.name,
        "balance_after": doc.balance_after,
        "razorpay": payout_result,
    }


# ------------------------------------------------------------- Rider settings
@frappe.whitelist()
def get_rider_settings():
    """Return the current rider's preferences (from their Rider profile)."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        return None
    doc = frappe.get_doc("Rider", rider)
    return {
        "preferred_language": doc.preferred_language or "English",
        "notifications_enabled": bool(doc.notifications_enabled),
        "accept_orders": bool(doc.accept_orders),
        "current_location": doc.current_location,
    }


@frappe.whitelist()
def update_rider_settings(**kwargs):
    """Update the current rider's preferences."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        frappe.throw(_("Rider profile not found"), frappe.ValidationError)
    doc = frappe.get_doc("Rider", rider)
    for field in ("preferred_language", "notifications_enabled", "accept_orders", "current_location"):
        if field in kwargs:
            doc.set(field, kwargs[field])
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True}


# ------------------------------------------------------------- Delivery tasks
@frappe.whitelist()
def get_my_tasks(status=None):
    """Return the current rider's delivery tasks (optionally filtered by status)."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        return []

    filters = {"assigned_rider": rider}
    if status:
        filters["status"] = status
    tasks = frappe.get_all(
        "Delivery Task",
        filters=filters,
        fields=[
            "name", "marketplace_order", "customer_name", "customer_phone",
            "status", "priority", "delivery_address", "pincode", "city",
            "cod_amount", "payment_status", "payout", "assigned_at",
            "picked_up_at", "delivered_at", "delivery_notes",
            "payment_mode", "cod_payment_status", "cod_otp_verified",
        ],
        order_by="modified desc",
    )
    return tasks


@frappe.whitelist()
def get_task(task):
    """Return one delivery task (ownership-checked)."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    doc = frappe.get_doc("Delivery Task", task)
    if not doc.has_permission("read"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    data = doc.as_dict()
    data["items"] = [
        {"item_name": i.item_name, "qty": i.qty, "rate": i.rate, "amount": i.amount}
        for i in doc.items
    ]
    return data


@frappe.whitelist()
def update_task_status(task, status, notes=None, proof=None, cod_collected=0):
    """Advance a delivery task's status (ownership-checked)."""
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    doc = frappe.get_doc("Delivery Task", task)
    if doc.assigned_rider != rider:
        frappe.throw(_("Not your task"), frappe.PermissionError)

    valid = {"Picked Up", "Out for Delivery", "Delivered", "Failed"}
    if status not in valid:
        frappe.throw(_("Invalid status transition"), frappe.ValidationError)

    if status == "Picked Up":
        doc.mark_picked_up()
    elif status == "Out for Delivery":
        doc.mark_out_for_delivery()
    elif status == "Delivered":
        doc.mark_delivered(proof=proof, notes=notes, cod_collected=int(cod_collected))
    elif status == "Failed":
        doc.mark_failed(reason=notes)
    return {"ok": True, "status": doc.status}


# ------------------------------------------------------- Admin (Rider Admin)
@frappe.whitelist()
def list_riders():
    """List all riders (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return frappe.get_all(
        "Rider",
        fields=["name", "rider_name", "phone", "status", "is_online", "total_deliveries", "earnings"],
        order_by="modified desc",
    )


@frappe.whitelist()
def list_unassigned_tasks():
    """List pending/unassigned delivery tasks (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return frappe.get_all(
        "Delivery Task",
        filters={"status": ["in", ["Pending", "Assigned"]]},
        fields=["name", "marketplace_order", "customer_name", "status", "priority", "city", "cod_amount"],
        order_by="modified desc",
    )


@frappe.whitelist()
def assign_task(task, rider):
    """Assign a delivery task to a rider (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc("Delivery Task", task)
    doc.assign_to_rider(rider)
    return {"ok": True, "status": doc.status}


@frappe.whitelist()
def create_task(**kwargs):
    """Create a delivery task (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc(
        {
            "doctype": "Delivery Task",
            "marketplace_order": kwargs.get("marketplace_order"),
            "customer_name": kwargs.get("customer_name"),
            "customer_phone": kwargs.get("customer_phone"),
            "delivery_address": kwargs.get("delivery_address"),
            "pincode": kwargs.get("pincode"),
            "city": kwargs.get("city"),
            "cod_amount": kwargs.get("cod_amount") or 0,
            "payment_status": kwargs.get("payment_status") or "Unpaid",
            "priority": kwargs.get("priority") or "Normal",
            "assigned_rider": kwargs.get("assigned_rider"),
        }
    )
    if kwargs.get("items"):
        for it in kwargs["items"]:
            doc.append("items", it)
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True, "task": doc.name}


# ------------------------------------------------------------- Payout processing
@frappe.whitelist()
def retry_payout(payout_id):
    """Retry a rejected/failed payout via Razorpay (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc("Rider Payout", payout_id)
    success, detail, payout_id_out = doc.process_razorpay()
    frappe.db.commit()
    return {"ok": True, "success": success, "detail": detail, "payout_id": payout_id_out}


@frappe.whitelist()
def get_payout_status(payout_id):
    """Check the live Razorpay status of a payout (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    from vyaprider.razorpay_payout_service import payout_status

    return payout_status(payout_id)


@frappe.whitelist()
def get_payout_settings():
    """Return Razorpay payout config (non-secret) for the admin UI."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    s = frappe.get_doc("Rider Settings")
    return {
        "razorpay_payouts_enabled": bool(s.razorpay_payouts_enabled),
        "razorpay_payouts_test_mode": bool(s.razorpay_payouts_test_mode),
        "razorpay_key_id": (s.razorpay_key_id or "").strip()[:8] + "..." if s.razorpay_key_id else "",
        "razorpay_x_account_number": s.razorpay_x_account_number,
        "razorpay_payout_mode": s.razorpay_payout_mode,
        "razorpay_payout_purpose": s.razorpay_payout_purpose,
    }


@frappe.whitelist()
def update_payout_settings(**kwargs):
    """Update Razorpay payout config (Rider Admin / System Manager)."""
    if not ("Rider Admin" in frappe.get_roles() or "System Manager" in frappe.get_roles()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    s = frappe.get_doc("Rider Settings")
    for field in ("razorpay_payouts_enabled", "razorpay_payouts_test_mode", "razorpay_key_id",
                  "razorpay_x_account_number", "razorpay_payout_mode", "razorpay_payout_purpose"):
        if field in kwargs:
            s.set(field, kwargs[field])
    if kwargs.get("razorpay_key_secret"):
        s.set("razorpay_key_secret", kwargs["razorpay_key_secret"])
    s.flags.ignore_permissions = True
    s.save(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True}


# ------------------------------------------------------------- Logistics webhook
@frappe.whitelist(allow_guest=True)
def receive_shipment_webhook():
    """Receive a shipment-status webhook from vyapship and auto-create a Delivery Task.

    Fired when a shipment reaches 'Out for Delivery' (or 'Delivered'/'Failed' to
    sync status). Uses the shared internal token for service-to-service auth.
    """
    token = None
    if frappe.request:
        token = frappe.request.headers.get("X-Internal-Token")
    expected = frappe.conf.get("vyapship_internal_token") or "vyapship-internal-demo"
    if token != expected:
        frappe.response["http_status_code"] = 403
        frappe.response["message"] = "Invalid internal token"
        return

    data = frappe.local.form_dict or {}
    if frappe.request and frappe.request.get_data():
        try:
            import json as _json

            parsed = _json.loads(frappe.request.get_data())
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, TypeError):
            pass

    marketplace_order = data.get("marketplace_order") or data.get("order")
    status = data.get("status")
    shipment = data.get("shipment")
    tracking = data.get("tracking_number")
    provider = data.get("provider")

    if not marketplace_order:
        frappe.response["http_status_code"] = 400
        frappe.response["message"] = "marketplace_order is required"
        return

    # Only react to statuses that create/update a rider delivery task
    if status in ("Out for Delivery", "Delivered", "Failed", "Cancelled"):
        task = _upsert_delivery_task_from_shipment(
            marketplace_order, status, shipment, tracking, provider
        )
        frappe.response["message"] = "OK"
        return {"success": True, "order": marketplace_order, "status": status, "task": task}

    frappe.response["message"] = "Ignored"
    return {"success": True, "order": marketplace_order, "status": status, "task": None}


def _upsert_delivery_task_from_shipment(marketplace_order, status, shipment, tracking, provider):
    """Create or update a Delivery Task for the shipment's marketplace order."""
    existing = frappe.get_all(
        "Delivery Task",
        filters={"marketplace_order": marketplace_order},
        fields=["name", "status"],
        limit_page_length=1,
    )

    # Pull shipment details from vyapship via cross-site API (or accept from payload)
    shipment_data = {}
    if shipment:
        try:
            shipment_data = _fetch_shipment_from_vyapship(shipment)
        except Exception:
            shipment_data = {}

    if existing:
        task = frappe.get_doc("Delivery Task", existing[0].name)
        if status == "Delivered":
            task.status = "Delivered"
            task.delivered_at = frappe.utils.now_datetime()
        elif status == "Failed":
            task.status = "Failed"
        elif status == "Cancelled":
            task.status = "Cancelled"
        task.flags.ignore_permissions = True
        task.save(ignore_permissions=True)
        frappe.db.commit()
        return task.name

    # Create a new Delivery Task
    doc = frappe.get_doc({
        "doctype": "Delivery Task",
        "marketplace_order": marketplace_order,
        "customer_name": shipment_data.get("customer_name"),
        "customer_phone": shipment_data.get("customer_phone"),
        "delivery_address": shipment_data.get("customer_address"),
        "pincode": shipment_data.get("delivery_pincode"),
        "city": shipment_data.get("city"),
        "cod_amount": shipment_data.get("cod_amount") or 0,
        "payment_status": "Unpaid" if (shipment_data.get("cod_amount") or 0) > 0 else "Paid",
        "status": "Out for Delivery",
    })
    # Map shipment items
    for it in shipment_data.get("shipment_items") or []:
        doc.append("items", {
            "item_name": it.get("item_name"),
            "qty": it.get("qty") or 1,
            "rate": it.get("rate") or 0,
        })
    # Auto-assign to an available rider (online preferred, then first rider)
    rider = _pick_available_rider()
    if rider:
        doc.assigned_rider = rider
        doc.assigned_at = frappe.utils.now_datetime()
    # Set payout from rider settings
    payout = frappe.get_cached_value("Rider Settings", "Rider Settings", "delivery_payout_per_order") or 30
    doc.payout = payout
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    frappe.db.commit()
    return doc.name


def _pick_available_rider():
    """Pick a rider to auto-assign: online first, then any active rider."""
    online = frappe.get_all(
        "Rider",
        filters={"is_online": 1, "status": "Available"},
        fields=["name"],
        order_by="rating desc",
        limit_page_length=1,
    )
    if online:
        return online[0].name
    any_rider = frappe.get_all("Rider", fields=["name"], limit_page_length=1)
    if any_rider:
        return any_rider[0].name
    return None


def _fetch_shipment_from_vyapship(shipment):
    """Fetch shipment details from the vyapship site (cross-site)."""
    import requests

    base = frappe.conf.get("vyapship_url") or "http://127.0.0.1:8004"
    url = f"{base}/api/method/vyapship.api.get_shipment"
    resp = requests.get(
        url,
        params={"shipment": shipment},
        headers={"X-Internal-Token": frappe.conf.get("vyapship_internal_token") or "vyapship-internal-demo"},
        timeout=10,
    )
    if resp.status_code == 200:
        msg = resp.json().get("message")
        if isinstance(msg, dict):
            return msg
    return {}


# ------------------------------------------------------------- COD delivery flow
def _current_rider_doc():
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Not logged in"), frappe.PermissionError)
    rider = frappe.db.get_value("Rider", {"user": user}, "name")
    if not rider:
        frappe.throw(_("Rider profile not found"), frappe.ValidationError)
    return rider


def _get_owned_task(task):
    rider = _current_rider_doc()
    doc = frappe.get_doc("Delivery Task", task)
    if doc.assigned_rider != rider:
        frappe.throw(_("Not your task"), frappe.PermissionError)
    return doc


@frappe.whitelist()
def get_cod_qr(task):
    """Return the Razorpay QR image (data URL) + status for a COD task."""
    doc = _get_owned_task(task)
    if doc.payment_mode != "COD":
        frappe.throw(_("This task is not COD."), frappe.ValidationError)
    if doc.cod_payment_status == "Paid":
        return {"already_paid": True, "amount_inr": doc.cod_amount, "paid": True}
    from vyaprider.razorpay_qr_service import create_cod_qr

    qr = create_cod_qr(doc)
    # Persist the QR id on the task. Only persist the image if it's a short
    # Razorpay URL; a data-URL (UPI fallback QR) is too large for the Data field,
    # so it is returned fresh in the response and never saved to the DocType.
    if not doc.cod_qr_id or doc.cod_qr_id != qr.get("qr_id"):
        doc.cod_qr_id = qr.get("qr_id")
        if not str(qr.get("image_url") or "").startswith("data:"):
            doc.cod_qr_image = qr.get("image_url")
        doc.flags.ignore_permissions = True
        doc.save(ignore_permissions=True)
        frappe.db.commit()
    return {
        "task": doc.name,
        "amount_inr": qr.get("amount_inr"),
        "qr_id": qr.get("qr_id"),
        "image_url": qr.get("image_url"),
        "paid": False,
        "fallback": bool(qr.get("fallback")),
        "upi_string": qr.get("upi_string"),
    }


@frappe.whitelist()
def check_cod_payment(task):
    """Poll Razorpay to see if the customer has paid the QR."""
    doc = _get_owned_task(task)
    if doc.cod_payment_status == "Paid":
        return {"paid": True, "amount_inr": doc.cod_amount}
    from vyaprider.razorpay_qr_service import check_qr_paid

    # UPI fallback QR: no Razorpay polling — let the rider confirm manually
    if (doc.cod_qr_id or "").startswith("upi-fallback-"):
        return {"paid": False, "amount_inr": doc.cod_amount, "fallback": True,
                "payments_amount_received": 0}

    result = check_qr_paid(doc)
    if result.get("paid"):
        doc.cod_payment_status = "Paid"
        doc.payment_status = "COD Collected"
        doc.flags.ignore_permissions = True
        doc.save(ignore_permissions=True)
        frappe.db.commit()
    return {"paid": bool(result.get("paid")), "amount_inr": doc.cod_amount,
            "payments_amount_received": result.get("payments_amount_received")}


@frappe.whitelist()
def mark_cod_paid(task):
    """Rider confirms COD payment collected manually (UPI-fallback QR path)."""
    doc = _get_owned_task(task)
    if doc.payment_mode != "COD":
        frappe.throw(_("This task is not COD."), frappe.ValidationError)
    doc.cod_payment_status = "Paid"
    doc.payment_status = "COD Collected"
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True, "cod_payment_status": doc.cod_payment_status}


@frappe.whitelist()
def send_cod_otp(task):
    """Send a delivery-verification OTP to the customer after COD is paid."""
    doc = _get_owned_task(task)
    if doc.payment_mode != "COD":
        frappe.throw(_("This task is not COD."), frappe.ValidationError)
    if doc.cod_payment_status != "Paid":
        frappe.throw(_("Collect the COD payment before sending the OTP."), frappe.ValidationError)
    if not doc.customer_phone:
        frappe.throw(_("Customer phone not available."), frappe.ValidationError)

    # Reuse the OTP service (customer OTP keyed by phone)
    from . import otp_service

    if not otp_service.can_resend(doc.customer_phone):
        frappe.throw(_("Please wait before resending the OTP."), frappe.ValidationError)
    otp, _expiry = otp_service.generate_otp(doc.customer_phone)
    otp_service.mark_sent(doc.customer_phone)
    result = otp_service.send_otp_sms(doc.customer_phone, otp)

    doc.cod_otp_sent_at = frappe.utils.now_datetime()
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"sent": result.get("sent"), "test": result.get("test"),
            "test_otp": otp if result.get("test") else None,
            "message": result.get("message")}


@frappe.whitelist()
def verify_cod_otp(task, otp):
    """Customer verifies the delivery OTP on the rider's device → confirms order."""
    doc = _get_owned_task(task)
    if doc.payment_mode != "COD":
        frappe.throw(_("This task is not COD."), frappe.ValidationError)
    if not doc.customer_phone:
        frappe.throw(_("Customer phone not available."), frappe.ValidationError)
    from . import otp_service

    if not otp_service.verify_otp(doc.customer_phone, otp):
        frappe.throw(_("Incorrect OTP. Please try again."), frappe.ValidationError)
    doc.cod_otp_verified = 1
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"ok": True, "otp_verified": True}


@frappe.whitelist()
def confirm_delivery(task, notes=None, proof=None):
    """Final step: photo of the delivered parcel → mark Delivered + notify logistics."""
    doc = _get_owned_task(task)
    if doc.payment_mode == "COD" and not doc.cod_otp_verified:
        frappe.throw(_("Verify the customer OTP before confirming delivery."), frappe.ValidationError)
    doc.mark_delivered(proof=proof, notes=notes, cod_collected=1 if doc.payment_mode == "COD" else 0)
    _notify_logistics_delivered(doc, proof=proof)
    return {"ok": True, "status": doc.status, "task": doc.name}


def _notify_logistics_delivered(doc, proof=None):
    """Tell vyapship the rider delivered the order (sync shipment → Delivered)."""
    import requests

    base = frappe.conf.get("vyapship_url") or "http://127.0.0.1:8004"
    token = frappe.conf.get("vyapship_internal_token") or "vyapship-internal-demo"
    try:
        requests.post(
            f"{base.rstrip('/')}/api/method/vyapship.api.receive_rider_delivery",
            json={"marketplace_order": doc.marketplace_order, "status": "Delivered",
                  "proof": proof or "", "task": doc.name},
            headers={"X-Internal-Token": token},
            timeout=10,
        )
    except Exception as e:  # noqa: BLE001
        frappe.log_error(title="Notify logistics delivery failed", message=str(e))
