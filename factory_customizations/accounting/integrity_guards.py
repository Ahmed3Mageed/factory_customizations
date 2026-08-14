# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

"""Master-data integrity guards and custody appointment validation (Phase 3.4b).

Master-data guards are registered as ``before_delete`` doc_events on Employee,
Account, Cost Center and Purchase Invoice. A master that is referenced by a
non-cancelled custody document cannot be deleted. Unlike Frappe's native link
checks, these guards also fire for ``force`` / ``ignore_links`` deletes and
carry a custody-domain error message.

Appointment validation: a Custody can only be submitted for an existing,
Active employee, and the appointment fields (employee, currency,
custody_account) are immutable once the custody is submitted.
"""

import frappe
from frappe import _

IMMUTABLE_APPOINTMENT_FIELDS = {
	"employee": "Custodian (Employee)",
	"currency": "Currency",
	"custody_account": "Custody Account",
}


# ---------------------------------------------------------------------------
# Appointment validation (Custody)
# ---------------------------------------------------------------------------

def validate_employee_appointment(employee, company=None):
	"""Custody submission requires an existing employee with status Active."""
	if not employee:
		frappe.throw(_("Custodian (Employee) is mandatory."))
	if not frappe.db.exists("Employee", employee):
		frappe.throw(_("Employee {0} does not exist.").format(frappe.bold(employee)))
	status = frappe.db.get_value("Employee", employee, "status")
	if status and status != "Active":
		frappe.throw(
			_("Employee {0} is {1} and cannot be appointed as a custodian.").format(
				frappe.bold(employee), status
			)
		)


def validate_appointment_immutability(doc):
	"""Appointment fields cannot change once the custody is submitted.

	Defaults applied by set_default_accounts() run before this check, and the
	comparison is against get_doc_before_save(), so a submitted custody can never
	swap its custodian, currency or custody account. An empty saved value is
	never treated as a change (this lets a draft that was saved before the
	defaults existed pick up defaults on its first submit)."""
	if doc.docstatus != 1:
		return
	before = doc.get_doc_before_save()
	if not before:
		return
	for field, label in IMMUTABLE_APPOINTMENT_FIELDS.items():
		old = before.get(field)
		if old and doc.get(field) != old:
			frappe.throw(
				_("{0} cannot be changed after the custody is submitted.").format(label)
			)


# ---------------------------------------------------------------------------
# Master-data delete guards
# ---------------------------------------------------------------------------

def _active_references(doctype, field, value):
	return frappe.get_all(
		doctype, filters={field: value, "docstatus": ["!=", 2]}, pluck="name", limit=1
	)


def _settlement_parent(item_filter):
	"""Return a non-cancelled Custody Settlement whose items match item_filter."""
	names = frappe.get_all(
		"Custody Settlement Item",
		filters={"parenttype": "Custody Settlement", **item_filter},
		pluck="parent",
	)
	for name in set(names):
		if frappe.db.get_value("Custody Settlement", name, "docstatus") != 2:
			return name
	return None


def before_delete_employee(doc, method=None):
	for doctype, field in (("Custody", "employee"), ("Custody Request", "employee")):
		refs = _active_references(doctype, field, doc.name)
		if refs:
			frappe.throw(
				_("Employee {0} is the custodian on {1} {2} and cannot be deleted. "
				  "Cancel and delete the custody documents first.").format(
					frappe.bold(doc.name), doctype, frappe.bold(refs[0])
				)
			)


def before_delete_account(doc, method=None):
	account_refs = (
		("Custody", "custody_account"),
		("Custody", "payment_account"),
		("Custody", "employee_payable_account"),
		("Custody Return", "return_to_account"),
		("Custody Replenishment", "payment_account"),
		("Custody Reimbursement", "payment_account"),
	)
	for doctype, field in account_refs:
		refs = _active_references(doctype, field, doc.name)
		if refs:
			frappe.throw(
				_("Account {0} is used by {1} {2} and cannot be deleted. "
				  "Cancel and delete the custody documents first.").format(
					frappe.bold(doc.name), doctype, frappe.bold(refs[0])
				)
			)
	parent = _settlement_parent({"account": doc.name})
	if parent:
		frappe.throw(
			_("Account {0} is used by Custody Settlement {1} and cannot be deleted. "
			  "Cancel and delete the settlement first.").format(
				frappe.bold(doc.name), frappe.bold(parent)
			)
		)


def before_delete_cost_center(doc, method=None):
	parent = _settlement_parent({"cost_center": doc.name})
	if parent:
		frappe.throw(
			_("Cost Center {0} is used by Custody Settlement {1} and cannot be deleted. "
			  "Cancel and delete the settlement first.").format(
				frappe.bold(doc.name), frappe.bold(parent)
			)
		)


def before_delete_purchase_invoice(doc, method=None):
	parent = _settlement_parent({"reference_doctype": "Purchase Invoice", "reference_name": doc.name})
	if parent:
		frappe.throw(
			_("Purchase Invoice {0} is referenced by Custody Settlement {1} and cannot be deleted. "
			  "Cancel and delete the settlement first.").format(
				frappe.bold(doc.name), frappe.bold(parent)
			)
		)


def before_cancel_purchase_invoice(doc, method=None):
	"""A Purchase Invoice settled through a Custody Settlement cannot be cancelled
	while that settlement is still active. Explicit app-owned guard: unlike the
	native dynamic-link check it always fires, carries a custody-specific error
	and runs before the invoice's docstatus write (zero mutation on rejection)."""
	parent = _settlement_parent({"reference_doctype": "Purchase Invoice", "reference_name": doc.name})
	if parent:
		frappe.throw(
			_("Purchase Invoice {0} cannot be cancelled while it is referenced by Custody Settlement {1}. "
			  "Cancel and delete the settlement first.").format(
				frappe.bold(doc.name), frappe.bold(parent)
			)
		)


def before_delete_supplier(doc, method=None):
	parent = _settlement_parent({"party_type": "Supplier", "party": doc.name})
	if parent:
		frappe.throw(
			_("Supplier {0} is used by Custody Settlement {1} and cannot be deleted. "
			  "Cancel and delete the settlement first.").format(
				frappe.bold(doc.name), frappe.bold(parent)
			)
		)
