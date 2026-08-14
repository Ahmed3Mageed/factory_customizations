# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from factory_customizations.accounting.authorization import require_custody_roles
from factory_customizations.accounting.custody_accounting import (
	cancel_payment_entry,
	get_total_personal_submitted,
	get_total_reimbursed_submitted,
	lock_custodies,
	submit_payment_entry,
	validate_payment_account,
)


class CustodyReimbursement(Document):
	def validate(self):
		self.validate_custody()
		self.sync_from_custody()
		self.validate_amount()
		self.validate_payment_account()

	def before_submit(self):
		require_custody_roles("reimburse", self)
		lock_custodies([self.custody])
		self.validate_personal_funding_available()

	def on_submit(self):
		self.create_payment_entry()
		self.update_custody_status()

	def on_cancel(self):
		lock_custodies([self.custody])
		cancel_payment_entry(self.payment_entry)
		self.db_set({"payment_entry": "", "status": "Cancelled"})
		self.update_custody_status()

	def on_trash(self):
		self.delete_linked_payment_entry()

	# ------------------------------------------------------------------
	# Validation
	# ------------------------------------------------------------------

	def validate_custody(self):
		if not self.custody:
			frappe.throw(_("Custody is mandatory."))
		custody = frappe.get_doc("Custody", self.custody)
		if custody.docstatus != 1:
			frappe.throw(_("Custody {0} must be submitted before a reimbursement can be made.").format(self.custody))

	def sync_from_custody(self):
		if not self.custody:
			return
		custody = frappe.get_cached_doc("Custody", self.custody)
		for field in ("employee", "company", "department", "custody_type", "currency"):
			if not self.get(field):
				self.set(field, custody.get(field))

	def validate_amount(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("Reimbursement amount must be greater than zero."))

	def validate_payment_account(self):
		if not self.company:
			return
		if not self.payment_account:
			frappe.throw(_("Payment Account is mandatory."))
		validate_payment_account(self.payment_account, self.company)

	def validate_personal_funding_available(self):
		"""Reimbursements pay back the employee's personal funding only."""
		total_personal = flt(get_total_personal_submitted(self.custody))
		total_reimbursed = flt(get_total_reimbursed_submitted(self.custody))
		if flt(self.amount) > (total_personal - total_reimbursed):
			frappe.throw(
				_(
					"Reimbursement of {0} exceeds the employee's reimbursable personal funding of {1} "
					"(personal funding {2} already reimbursed {3})."
				).format(flt(self.amount), total_personal - total_reimbursed, total_personal, total_reimbursed)
			)

	# ------------------------------------------------------------------
	# Accounting
	# ------------------------------------------------------------------

	def create_payment_entry(self):
		custody = frappe.get_doc("Custody", self.custody)
		posting_date = getdate(self.reimbursement_date or frappe.utils.today())
		pe_name = submit_payment_entry(
			company=self.company,
			posting_date=posting_date,
			payment_type="Pay",
			party_type="Employee",
			party=self.employee,
			paid_from=self.payment_account,
			paid_to=custody.employee_payable_account,
			amount=self.amount,
			reference_doc=self,
			custody=self.custody,
			dependency_field="custody_reimbursement",
			dependency_value=self.name,
			remark=_("Reimburse employee {0} {1} against custody {2}").format(self.employee, self.amount, self.custody),
		)
		self.db_set({"payment_entry": pe_name, "status": "Submitted"})

	def update_custody_status(self):
		frappe.get_doc("Custody", self.custody).update_custody_status()

	def delete_linked_payment_entry(self):
		# on_cancel clears `payment_entry`; locate the cancelled Payment Entry via
		# the app-owned PE.custody_reimbursement link and force-delete it.
		pe_name = frappe.db.get_value("Payment Entry", {"custody_reimbursement": self.name})
		if pe_name and frappe.db.get_value("Payment Entry", pe_name, "docstatus") == 2:
			frappe.delete_doc("Payment Entry", pe_name, force=True, ignore_missing=True)
