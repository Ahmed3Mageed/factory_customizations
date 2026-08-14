# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from factory_customizations.accounting.authorization import require_custody_roles
from factory_customizations.accounting.custody_accounting import (
	get_current_balance,
	lock_custodies,
	make_amount_fields,
	validate_custody_account,
)


class CustodyTransfer(Document):
	def validate(self):
		if not self.status:
			self.status = "Draft"
		self.validate_approval_invalidation()
		self.validate_date()
		self.load_and_validate_custodies()
		self.validate_amount()

	def validate_approval_invalidation(self):
		"""If an Approved draft transfer is materially modified prior to submission
		(amount, custodies, date, company), invalidate the approval, reset status
		back to Draft, and clear approval audit fields so fresh approval is required."""
		if self.docstatus != 0:
			return
		before = self.get_doc_before_save()
		if not before or before.get("status") != "Approved":
			return

		material_fields = (
			"amount",
			"source_custody",
			"destination_custody",
			"posting_date",
			"company",
		)
		if any(self.get(f) != before.get(f) for f in material_fields):
			self.status = "Draft"
			self.approved_by = None
			self.approved_on = None
			self.approval_remark = None
			frappe.msgprint(
				_("Transfer approval has been invalidated due to material changes. Fresh approval is required before submission."),
				alert=True,
			)

	# ------------------------------------------------------------------
	# Approval workflow
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def approve(self, reason=None):
		require_custody_roles("approve", self)
		self._validate_maker_checker()
		if self.docstatus != 0:
			frappe.throw(_("Only a draft/pending transfer can be approved."))
		if self.status not in ("Draft", "Pending Approval", "Rejected"):
			frappe.throw(_("Only a Draft or Pending Approval transfer can be approved."))

		self.db_set(
			{
				"status": "Approved",
				"approved_by": frappe.session.user,
				"approved_on": frappe.utils.today(),
				"approval_remark": reason,
			}
		)
		self.status = "Approved"
		self.approved_by = frappe.session.user
		self.approved_on = frappe.utils.today()
		self.approval_remark = reason
		frappe.msgprint(_("Custody Transfer {0} has been approved.").format(self.name), alert=True)
		return True

	@frappe.whitelist()
	def reject(self, reason=None):
		require_custody_roles("approve", self)
		self._validate_maker_checker()
		if self.docstatus != 0:
			frappe.throw(_("Only a draft/pending transfer can be rejected."))
		if self.status not in ("Draft", "Pending Approval"):
			frappe.throw(_("Only a Draft or Pending Approval transfer can be rejected."))

		self.db_set(
			{
				"status": "Rejected",
				"approved_by": frappe.session.user,
				"approved_on": frappe.utils.today(),
				"approval_remark": reason or _("Rejected"),
			}
		)
		self.status = "Rejected"
		self.approved_by = frappe.session.user
		self.approved_on = frappe.utils.today()
		self.approval_remark = reason or _("Rejected")
		frappe.msgprint(_("Custody Transfer {0} has been rejected.").format(self.name), alert=True)
		return True

	def _validate_maker_checker(self):
		"""Maker-Checker guard: the creator (owner) cannot approve or reject their own transfer."""
		if frappe.session.user == "Administrator":
			return
		if self.owner and frappe.session.user == self.owner:
			frappe.throw(
				_("Self-approval is not permitted: the creator of a transfer ({0}) cannot approve or reject it.").format(
					frappe.bold(self.owner)
				),
				title=_("Maker-Checker Violation"),
			)

	# ------------------------------------------------------------------
	# Submit / Cancel lifecycle
	# ------------------------------------------------------------------

	def before_submit(self):
		require_custody_roles("transfer", self)
		self.load_and_validate_custodies()

		# Transfer Approval enforcement (global setting OR cross-employee)
		is_cross_employee = (self.source_employee != self.destination_employee)
		require_setting = frappe.get_single_value("Custody Settings", "require_transfer_approval")
		needs_approval = bool(require_setting) or is_cross_employee
		if needs_approval and self.status != "Approved":
			frappe.throw(
				_("Custody Transfer {0} requires approval before submission (current status: {1}).").format(
					self.name, self.status
				)
			)

		lock_custodies(self._involved_custodies())
		self.validate_amount()
		self.validate_source_balance()
		self.status = "Submitted"

	def on_submit(self):
		self.db_set("status", "Submitted")
		if self.requires_journal_entry():
			self.create_journal_entry()
		self.add_history()
		self.update_custody_statuses()

	def on_cancel(self):
		self.source = frappe.get_doc("Custody", self.source_custody)
		self.destination = frappe.get_doc("Custody", self.destination_custody)
		lock_custodies(self._involved_custodies())

		# Frappe sets this document to Cancelled before calling on_cancel, so the
		# active transfer is already excluded from the calculated balance. Funds are
		# fungible, so cancellation is allowed when the post-removal balance remains
		# non-negative, equivalent to pre-cancel balance >= transfer amount.
		destination_balance_after_removal = flt(get_current_balance(self.destination_custody))
		if destination_balance_after_removal < 0:
			frappe.throw(
				_("Transfer {0} cannot be cancelled because destination custody {1} has only {2} available.").format(
					flt(self.amount), self.destination_custody,
					destination_balance_after_removal + flt(self.amount)
				)
			)

		if self.journal_entry:
			journal_entry = frappe.get_doc("Journal Entry", self.journal_entry)
			if journal_entry.docstatus == 1:
				journal_entry.cancel()

		self.remove_history()
		self.db_set("status", "Cancelled")
		self.update_custody_statuses()

	def on_trash(self):
		if self.journal_entry and frappe.db.exists("Journal Entry", self.journal_entry):
			if frappe.db.get_value("Journal Entry", self.journal_entry, "docstatus") == 2:
				frappe.delete_doc("Journal Entry", self.journal_entry, force=True, ignore_missing=True)

	def validate_date(self):
		if not self.posting_date:
			self.posting_date = frappe.utils.today()

	def load_and_validate_custodies(self):
		if not self.source_custody or not self.destination_custody:
			frappe.throw(_("Source Custody and Destination Custody are mandatory."))
		if self.source_custody == self.destination_custody:
			frappe.throw(_("Source Custody and Destination Custody must be different."))

		self.source = frappe.get_doc("Custody", self.source_custody)
		self.destination = frappe.get_doc("Custody", self.destination_custody)
		for label, custody in ((_("Source"), self.source), (_("Destination"), self.destination)):
			if custody.docstatus != 1:
				frappe.throw(_("{0} custody {1} must be submitted.").format(label, custody.name))
			if custody.status in ("Awaiting Funding", "Closed", "Cancelled"):
				frappe.throw(_("{0} custody {1} is {2} and cannot participate in a transfer.").format(
					label, custody.name, custody.status
				))
			if custody.company != self.company:
				frappe.throw(_("{0} custody {1} belongs to Company {2}, not {3}.").format(
					label, custody.name, custody.company, self.company
				))

		if self.source.currency != self.destination.currency:
			frappe.throw(_("Source and destination custodies must use the same currency."))
		self.source_employee = self.source.employee
		self.destination_employee = self.destination.employee
		self.currency = self.source.currency
		self.source_custody_account = self.source.custody_account
		self.destination_custody_account = self.destination.custody_account
		if self.source.employee != self.destination.employee and not frappe.get_single_value(
			"Custody Settings", "allow_cross_employee_transfer"
		):
			frappe.throw(_("Cross-employee custody transfers are disabled in Custody Settings."))
		validate_custody_account(self.source.custody_account, self.company)
		validate_custody_account(self.destination.custody_account, self.company)

	def validate_amount(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("Transfer amount must be greater than zero."))

	def validate_source_balance(self):
		balance = flt(get_current_balance(self.source_custody))
		if flt(self.amount) > balance:
			frappe.throw(_("Transfer amount {0} exceeds source custody balance {1}.").format(
				flt(self.amount), balance
			))

	def requires_journal_entry(self):
		return (
			self.source_employee != self.destination_employee
			or self.source_custody_account != self.destination_custody_account
		)

	def create_journal_entry(self):
		journal_entry = frappe.get_doc({
			"doctype": "Journal Entry",
			"company": self.company,
			"posting_date": getdate(self.posting_date),
			"voucher_type": "Journal Entry",
			"user_remark": _("Custody transfer {0}: {1} to {2}").format(
				self.name, self.source_custody, self.destination_custody
			),
			"accounts": [
				self._journal_row(self.destination_custody_account, self.destination_employee, "debit"),
				self._journal_row(self.source_custody_account, self.source_employee, "credit"),
			],
		})
		journal_entry.insert(ignore_permissions=True)
		journal_entry.submit()
		self.db_set("journal_entry", journal_entry.name)
		self.journal_entry = journal_entry.name

	def _journal_row(self, account, employee, side):
		row = {
			"account": account,
			"party_type": "Employee",
			"party": employee,
		}
		make_amount_fields(row, account, self.amount, self.company, getdate(self.posting_date), side)
		return row

	def add_history(self):
		self.source.add_transfer_history(self, "Transfer Out")
		self.destination.add_transfer_history(self, "Transfer In")

	def remove_history(self):
		self.source.remove_transfer_history(self.name)
		self.destination.remove_transfer_history(self.name)

	def update_custody_statuses(self):
		frappe.get_doc("Custody", self.source_custody).update_custody_status()
		frappe.get_doc("Custody", self.destination_custody).update_custody_status()

	def _involved_custodies(self):
		return sorted({name for name in (self.source_custody, self.destination_custody) if name})
