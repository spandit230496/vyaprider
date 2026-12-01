# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class RiderPayout(Document):
    def validate(self):
        # Snapshot the rider name + earnings state
        if self.rider and not self.rider_name:
            self.rider_name = frappe.db.get_value("Rider", self.rider, "rider_name")
        if not self.total_earnings and self.rider:
            self.total_earnings = frappe.db.get_value("Rider", self.rider, "earnings") or 0
        # Snapshot the rider's bank details at request time
        if self.rider and not self.rider_account_number:
            self._snapshot_rider_bank_details()
        # A rider cannot request more than their available earnings
        if self.is_new() and self.status in ("Pending", "Processing"):
            available = frappe.db.get_value("Rider", self.rider, "earnings") or 0
            if self.amount > available:
                frappe.throw(f"Requested {self.amount} exceeds available earnings ({available})")
        if self.amount and self.total_earnings:
            self.balance_after = self.total_earnings - self.amount

    def _snapshot_rider_bank_details(self):
        rider = frappe.get_doc("Rider", self.rider)
        self.rider_account_holder = rider.account_holder
        self.rider_bank_name = rider.bank_name
        self.rider_account_number = rider.account_number
        self.rider_ifsc = rider.ifsc_code
        self.rider_upi = rider.upi_id
        self.rider_email = rider.email
        self.rider_phone = rider.phone

    def process_razorpay(self):
        """Disburse via Razorpay. Returns (success, detail, payout_id)."""
        from vyaprider.razorpay_payout_service import process_payout

        success, detail, payout_id = process_payout(self)
        if success:
            self.status = "Processing"
            self.razorpay_payout_id = payout_id
            self.payout_date = frappe.utils.today()
            self.flags.ignore_permissions = True
            self.save(ignore_permissions=True)
            frappe.db.commit()
        else:
            self.status = "Rejected"
            self.notes = detail
            self.flags.ignore_permissions = True
            self.save(ignore_permissions=True)
            frappe.db.commit()
        return success, detail, payout_id

    def on_update(self):
        # When marked Paid, deduct from the rider's earnings
        if self.status == "Paid" and self.rider:
            rider = frappe.get_doc("Rider", self.rider)
            rider.earnings = max(0, (rider.earnings or 0) - (self.amount or 0))
            rider.flags.ignore_permissions = True
            rider.save(ignore_permissions=True)
            frappe.db.commit()


def get_permission_query_conditions(user):
    """Riders see ONLY their own payouts."""
    if not user:
        user = frappe.session.user
    if user in ("Administrator", "System Manager"):
        return None
    if "Rider Admin" in frappe.get_roles(user):
        return None
    if "Rider" in frappe.get_roles(user):
        rider = frappe.db.get_value("Rider", {"user": user}, "name")
        if rider:
            return f"(`tabRider Payout`.`rider` = {frappe.db.escape(rider)})"
        return "(`tabRider Payout`.`rider` = '__no_rider__')"
    return "(`tabRider Payout`.`rider` = '__no_rider__')"


def has_permission(doc, user=None, permission_type=None):
    if not user:
        user = frappe.session.user
    if user in ("Administrator", "System Manager"):
        return True
    if "Rider Admin" in frappe.get_roles(user):
        return True
    if "Rider" in frappe.get_roles(user):
        rider = frappe.db.get_value("Rider", {"user": user}, "name")
        return doc.rider == rider
    return False
