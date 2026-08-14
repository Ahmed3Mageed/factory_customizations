# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from factory_customizations.accounting.authorization import require_custody_roles
from factory_customizations.accounting.custody_accounting import (
	cancel_payment_entry,
	lock_custodies,
	submit_payment_entry,
	validate_payment_account,
)


class CustodyReplenishment(Document):
	def validate(self):
		self.validate_custody()
		self.sync_from_custody()
		self.validate_amount()
		self.validate_payment_account()

	def before_submit(self):
		require_custody_roles("replenish", self)
		lock_custodies([self.custody])
		self.validate_custody_for_replenishment()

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
			frappe.throw(_("Custody {0} must be submitted before it can be replenished.").format(self.custody))

	def sync_from_custody(self):
		if not self.custody:
			return
		custody = frappe.get_cached_doc("Custody", self.custody)
		for field in ("employee", "company", "department", "custody_type", "currency"):
			if not self.get(field):
				self.set(field, custody.get(field))

	def validate_amount(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("Replenishment amount must be greater than zero."))

	def validate_payment_account(self):
		if not self.company:
			return
		if not self.payment_account:
			frappe.throw(_("Payment Account is mandatory."))
		validate_payment_account(self.payment_account, self.company)

	def validate_custody_for_replenishment(self):
		custody = frappe.get_doc("Custody", self.custody)
		if custody.custody_type != "Permanent":
			frappe.throw(_("Replenishment is allowed only for Permanent custody."))
		if custody.status not in ("Issued", "Active"):
			frappe.throw(
				_("Replenishment is allowed only for Issued/Active custody (current status: {0}).").format(
					custody.status
				)
			)
		if self.company != custody.company:
			frappe.throw(_("Replenishment Company does not match the custody Company."))

	# ------------------------------------------------------------------
	# Accounting
	# ------------------------------------------------------------------

	def create_payment_entry(self):
		custody = frappe.get_doc("Custody", self.custody)
		posting_date = getdate(self.replenishment_date or frappe.utils.today())
		pe_name = submit_payment_entry(
			company=self.company,
			posting_date=posting_date,
			payment_type="Pay",
			party_type="Employee",
			party=self.employee,
			paid_from=self.payment_account,
			paid_to=custody.custody_account,
			amount=self.amount,
			reference_doc=self,
			custody=self.custody,
			dependency_field="custody_replenishment",
			dependency_value=self.name,
			remark=_("Replenish custody {0} by {1}").format(self.custody, self.amount),
		)
		self.db_set({"payment_entry": pe_name, "status": "Submitted"})

	def update_custody_status(self):
		frappe.get_doc("Custody", self.custody).update_custody_status()

	def delete_linked_payment_entry(self):
		# on_cancel clears `payment_entry`; locate the cancelled Payment Entry via
		# the app-owned PE.custody_replenishment link and force-delete it.
		pe_name = frappe.db.get_value("Payment Entry", {"custody_replenishment": self.name})
		if pe_name and frappe.db.get_value("Payment Entry", pe_name, "docstatus") == 2:
			frappe.delete_doc("Payment Entry", pe_name, force=True, ignore_missing=True)
