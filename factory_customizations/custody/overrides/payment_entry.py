# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt

try:
	from hrms.overrides.employee_payment_entry import EmployeePaymentEntry as BasePaymentEntry
	from hrms.overrides.employee_payment_entry import (
		get_payment_reference_details as base_get_payment_reference_details,
	)
except ImportError:
	from erpnext.accounts.doctype.payment_entry.payment_entry import PaymentEntry as BasePaymentEntry
	from erpnext.accounts.doctype.payment_entry.payment_entry import (
		get_reference_details as base_get_payment_reference_details,
	)


class CustodyPaymentEntry(BasePaymentEntry):
	def get_valid_reference_doctypes(self):
		valid = super().get_valid_reference_doctypes() or ()
		if self.party_type == "Employee":
			return tuple(set(valid) | {"Custody", "Custody Request"})
		return valid

	def set_missing_ref_details(
		self,
		force: bool = False,
		update_ref_details_only_for: list | None = None,
		reference_exchange_details: dict | None = None,
	) -> None:
		super().set_missing_ref_details(
			force=force,
			update_ref_details_only_for=update_ref_details_only_for,
			reference_exchange_details=reference_exchange_details,
		)
		for d in self.get("references"):
			if d.reference_doctype == "Custody" and d.reference_name:
				custody = frappe.db.get_value(
					"Custody", d.reference_name, ["amount", "balance", "status", "custody_account"], as_dict=True
				)
				if custody:
					if not d.total_amount or force:
						d.total_amount = flt(custody.amount)
					if not d.outstanding_amount or force:
						if custody.status == "Awaiting Funding":
							d.outstanding_amount = flt(custody.amount)
						elif self.payment_type == "Receive":
							d.outstanding_amount = flt(custody.balance) if flt(custody.balance) > 0 else flt(d.allocated_amount)
						else:
							d.outstanding_amount = max(flt(custody.balance), flt(d.allocated_amount or custody.amount))
					if not d.exchange_rate or force:
						d.exchange_rate = 1.0
					if not d.account or force:
						d.account = custody.custody_account


@frappe.whitelist()
def get_custody_payment_reference_details(
	reference_doctype: str,
	reference_name: str,
	party_account_currency: str,
	party_type: str | None = None,
	party: str | None = None,
):
	"""Returns payment reference details with Custody support."""
	if reference_doctype == "Custody":
		frappe.has_permission(reference_doctype, "read", reference_name, throw=True)
		ref_doc = frappe.get_doc(reference_doctype, reference_name)
		total_amount = flt(ref_doc.amount)
		if ref_doc.status == "Awaiting Funding":
			outstanding_amount = flt(ref_doc.amount)
		else:
			outstanding_amount = flt(ref_doc.balance) if flt(ref_doc.balance) > 0 else flt(ref_doc.amount)
		return frappe._dict(
			{
				"due_date": ref_doc.get("expected_return_date") or ref_doc.get("issue_date"),
				"total_amount": total_amount,
				"outstanding_amount": outstanding_amount,
				"exchange_rate": 1.0,
				"account": ref_doc.custody_account,
			}
		)
	else:
		return base_get_payment_reference_details(
			reference_doctype, reference_name, party_account_currency, party_type, party
		)
