# Copyright (c) 2026, Sandip Pandit
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class Rider(Document):
    def validate(self):
        if self.phone:
            import re

            digits = re.sub(r"\D", "", (self.phone or "").strip())
            if digits.startswith("91") and len(digits) == 12:
                digits = digits[2:]
            if not re.fullmatch(r"[6-9]\d{9}", digits):
                frappe.throw(f"Invalid Indian mobile number: {self.phone}")
            self.phone = digits

    def before_insert(self):
        # Auto-link the User if a Rider record is created with an existing phone
        if self.phone and not self.user:
            user = frappe.db.get_value(
                "User", {"mobile_no": self.phone, "enabled": 1}, "name"
            )
            if user:
                self.user = user

    def on_update(self):
        # Keep the linked User's mobile_no in sync
        if self.user:
            frappe.db.set_value("User", self.user, "mobile_no", self.phone)


def get_permission_query_conditions(user):
    """Riders see ONLY their own Rider record."""
    if not user:
        user = frappe.session.user
    if user in ("Administrator", "System Manager"):
        return None
    if "Rider Admin" in frappe.get_roles(user):
        return None
    if "Rider" in frappe.get_roles(user):
        rider = frappe.db.get_value("Rider", {"user": user}, "name")
        if rider:
            return f"(`tabRider`.`name` = {frappe.db.escape(rider)})"
        return "(`tabRider`.`name` = '__no_rider__')"
    return "(`tabRider`.`name` = '__no_rider__')"


def has_permission(doc, user=None, permission_type=None):
    """Single-doc gate: riders access only their own record."""
    if not user:
        user = frappe.session.user
    if user in ("Administrator", "System Manager"):
        return True
    if "Rider Admin" in frappe.get_roles(user):
        return True
    if "Rider" in frappe.get_roles(user):
        return doc.user == user
    return False
