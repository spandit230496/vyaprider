# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class DeliveryTask(Document):
    def validate(self):
        # Auto-fill payout from settings
        if not self.payout:
            settings = frappe.get_cached_doc("Rider Settings")
            self.payout = settings.get("delivery_payout_per_order") or 0
        # Payment mode: COD if there is a COD amount, else Prepaid.
        # NOTE: For Select fields Frappe auto-defaults to the FIRST option
        # ("Prepaid"), so we cannot rely on `if not self.payment_mode`.
        # COD is deterministic: a COD task always has cod_amount > 0.
        if self.is_new():
            self.payment_mode = "COD" if (self.cod_amount or 0) > 0 else "Prepaid"

    def assign_to_rider(self, rider):
        """Assign this task to a rider and set the status."""
        self.assigned_rider = rider
        self.status = "Assigned"
        self.assigned_at = frappe.utils.now_datetime()
        self.flags.ignore_permissions = True
        self.save(ignore_permissions=True)
        frappe.db.commit()
        return self.status

    def mark_picked_up(self):
        self.status = "Picked Up"
        self.picked_up_at = frappe.utils.now_datetime()
        self.flags.ignore_permissions = True
        self.save(ignore_permissions=True)
        frappe.db.commit()
        return self.status

    def mark_out_for_delivery(self):
        self.status = "Out for Delivery"
        self.flags.ignore_permissions = True
        self.save(ignore_permissions=True)
        frappe.db.commit()
        return self.status

    def mark_delivered(self, proof=None, notes=None, cod_collected=None):
        self.status = "Delivered"
        self.delivered_at = frappe.utils.now_datetime()
        if proof:
            self.proof_of_delivery = proof
        if notes:
            self.delivery_notes = notes
        if cod_collected:
            self.payment_status = "COD Collected"
        elif self.payment_status == "Unpaid":
            self.payment_status = "Paid"
        self.flags.ignore_permissions = True
        self.save(ignore_permissions=True)
        frappe.db.commit()
        self._increment_rider_stats()
        return self.status

    def mark_failed(self, reason=None):
        self.status = "Failed"
        if reason:
            self.delivery_notes = reason
        self.flags.ignore_permissions = True
        self.save(ignore_permissions=True)
        frappe.db.commit()
        return self.status

    def _increment_rider_stats(self):
        if not self.assigned_rider:
            return
        rider = frappe.get_doc("Rider", self.assigned_rider)
        rider.total_deliveries = (rider.total_deliveries or 0) + 1
        rider.today_deliveries = (rider.today_deliveries or 0) + 1
        rider.earnings = (rider.earnings or 0) + (self.payout or 0)
        rider.status = "Available"
        rider.flags.ignore_permissions = True
        rider.save(ignore_permissions=True)
        frappe.db.commit()


def get_permission_query_conditions(user):
    """Riders see ONLY their own assigned tasks."""
    if not user:
        user = frappe.session.user
    if user in ("Administrator", "System Manager"):
        return None
    if "Rider Admin" in frappe.get_roles(user):
        return None
    if "Rider" in frappe.get_roles(user):
        rider = frappe.db.get_value("Rider", {"user": user}, "name")
        if rider:
            return f"(`tabDelivery Task`.`assigned_rider` = {frappe.db.escape(rider)})"
        return "(`tabDelivery Task`.`assigned_rider` = '__no_rider__')"
    return "(`tabDelivery Task`.`assigned_rider` = '__no_rider__')"


def has_permission(doc, user=None, permission_type=None):
    """Single-doc gate: riders access only tasks assigned to them."""
    if not user:
        user = frappe.session.user
    if user in ("Administrator", "System Manager"):
        return True
    if "Rider Admin" in frappe.get_roles(user):
        return True
    if "Rider" in frappe.get_roles(user):
        rider = frappe.db.get_value("Rider", {"user": user}, "name")
        return doc.assigned_rider == rider
    return False
