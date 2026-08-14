# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from factory_customizations.accounting.authorization import require_custody_roles
from factory_customizations.accounting.custody_accounting import (
	cancel_payment_entry,
	get_current_balance,
	lock_custodies,
	submit_payment_entry,
	validate_payment_account,
)


class CustodyReturn(Document):
	def validate(self):
		self.validate_custody()
		self.sync_from_custody()
		self.validate_amount()
		self.validate_return_to_account()

	def before_submit(self):
		require_custody_roles("return", self)
		lock_custodies([self.custody])
		self.validate_available_balance()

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
			frappe.throw(_("Custody {0} must be submitted before cash can be returned.").format(self.custody))
		if custody.status in ("Awaiting Funding", "Closed", "Cancelled"):
			frappe.throw(
				_("Cash cannot be returned to a custody in status {0}.").format(custody.status)
			)

	def sync_from_custody(self):
		if not self.custody:
			return
		custody = frappe.get_cached_doc("Custody", self.custody)
		for field in ("employee", "company", "department", "custody_type", "currency"):
			if not self.get(field):
				self.set(field, custody.get(field))

	def validate_amount(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("Return amount must be greater than zero."))

	def validate_return_to_account(self):
		if not self.company:
			return
		if not self.return_to_account:
			frappe.throw(_("Return To Account is mandatory."))
		validate_payment_account(self.return_to_account, self.company)

	def validate_available_balance(self):
		"""Return cannot exceed the current available custody balance."""
		balance = flt(get_current_balance(self.custody))
		if flt(self.amount) > balance:
			frappe.throw(
				_("Return amount {0} cannot exceed the current custody balance {1}.").format(
					flt(self.amount), balance
				)
			)

	# ------------------------------------------------------------------
	# Accounting
	# ------------------------------------------------------------------

	def create_payment_entry(self):
		custody = frappe.get_doc("Custody", self.custody)
		posting_date = getdate(self.return_date or frappe.utils.today())
		# Receive: paid_from = party (Custody/Receivable, credited -> reduces the
		# custody balance), paid_to = Cash/Bank (debited -> cash in). The party
		# (Employee) is only allowed on the Receivable side.
		pe_name = submit_payment_entry(
			company=self.company,
			posting_date=posting_date,
			payment_type="Receive",
			party_type="Employee",
			party=self.employee,
			paid_from=custody.custody_account,
			paid_to=self.return_to_account,
			amount=self.amount,
			reference_doc=self,
			custody=self.custody,
			dependency_field="custody_return",
			dependency_value=self.name,
			remark=_("Return {0} from custody {1}").format(self.amount, self.custody),
		)
		self.db_set({"payment_entry": pe_name, "status": "Submitted"})

	def update_custody_status(self):
		frappe.get_doc("Custody", self.custody).update_custody_status()

	def delete_linked_payment_entry(self):
		# on_cancel clears `payment_entry`, so locate the (cancelled) Payment Entry
		# through the app-owned PE.custody_return link and force-delete it. force
		# is required because the cancelled PE is back-linked by its balanced GL
		# entries and by this row until it is removed; GL/PLE rows are never
		# touched directly.
		pe_name = frappe.db.get_value("Payment Entry", {"custody_return": self.name})
		if pe_name and frappe.db.get_value("Payment Entry", pe_name, "docstatus") == 2:
			frappe.delete_doc("Payment Entry", pe_name, force=True, ignore_missing=True)
