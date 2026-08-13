# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from factory_customizations.accounting.custody_accounting import (
	get_current_balance,
	get_default_account,
	get_reference_meta,
	get_reference_outstanding as _get_ref_outstanding,
	party_line,
	submit_journal_entry,
	validate_employee_payable_account,
	validate_payment_account,
	validate_party,
	validate_reference,
)


class CustodySettlement(Document):
	def validate(self):
		self.validate_company_and_custody()
		self.validate_dates()
		self.validate_items()
		self.validate_totals()
		self.validate_balance_availability()
		self.validate_conditional_accounts()

	def before_submit(self):
		self.validate_balance_availability()

	def on_submit(self):
		self._create_settlement_journal_entry()
		self.add_history_to_custody()
		self.update_custody_status()

	def on_cancel(self):
		self.remove_history_from_custody()
		self._cancel_journal_entry()
		self.update_custody_status()

	# ------------------------------------------------------------------
	# Validation
	# ------------------------------------------------------------------

	def validate_company_and_custody(self):
		if not self.company:
			frappe.throw(_("Company is mandatory."))
		if not self.custody:
			frappe.throw(_("Custody is mandatory."))

		custody = frappe.get_doc("Custody", self.custody)
		if custody.docstatus != 1:
			frappe.throw(_("Custody {0} must be submitted before settlement.").format(self.custody))
		if custody.status in ("Closed", "Cancelled"):
			frappe.throw(_("Custody {0} is {1} and cannot be settled.").format(self.custody, custody.status))
		if custody.company != self.company:
			frappe.throw(_("Custody {0} belongs to Company {1}.").format(self.custody, custody.company))

	def validate_dates(self):
		if not self.posting_date:
			self.posting_date = frappe.utils.today()
		custody_posting = frappe.db.get_value("Custody", self.custody, "issue_date")
		if custody_posting and getdate(self.posting_date) < getdate(custody_posting):
			frappe.throw(
				_("Settlement posting date cannot be earlier than the custody posting date {0}.").format(custody_posting)
			)

	def validate_items(self):
		if not self.get("items"):
			frappe.throw(_("At least one settlement item is required."))
		for item in self.get("items"):
			if flt(item.debit) <= 0:
				frappe.throw(_("Row {0}: Debit amount must be greater than zero.").format(item.idx))
			if item.personal_amount is None:
				item.personal_amount = 0
			if flt(item.personal_amount) < 0:
				frappe.throw(_("Row {0}: Personal amount cannot be negative.").format(item.idx))
			if flt(item.personal_amount) > flt(item.debit):
				frappe.throw(
					_("Row {0}: Personal amount {1} cannot exceed the debit amount {2}.").format(
						item.idx, flt(item.personal_amount), flt(item.debit)
					)
				)
			validate_party(item.party_type, item.party, self.company)
			validate_reference(self, item)

	def validate_totals(self):
		self.total_debit = flt(sum(flt(i.debit) for i in self.get("items")))
		self.total_personal = flt(sum(flt(i.personal_amount) for i in self.get("items")))
		self.custody_consumed = flt(self.total_debit - self.total_personal)
		self.total_settled = self.total_debit
		self.returned_amount = flt(self.returned_amount)
		self.balance_before = flt(get_current_balance(self.custody))
		self.balance_after = flt(self.balance_before - self.custody_consumed - self.returned_amount)

		if flt(self.total_settled) <= 0:
			frappe.throw(_("Total settlement amount must be greater than zero."))
		if self.custody_consumed < 0:
			frappe.throw(_("Total personal amount cannot exceed total debit amount."))

	def validate_balance_availability(self):
		"""The custody portion (and any return) must be covered by the current custody balance.
		The personal portion is funded by the employee and is never constrained by the custody balance."""
		balance_before = flt(get_current_balance(self.custody))
		if flt(self.custody_consumed) > balance_before:
			frappe.throw(
				_(
					"Settlement exceeds the current custody balance. Custody portion {0} is greater than the "
					"available balance {1}. Increase the personal (employee-funded) portion or reduce the amount."
				).format(flt(self.custody_consumed), balance_before)
			)
		if flt(self.returned_amount) > flt(balance_before - self.custody_consumed):
			frappe.throw(
				_("Returned amount {0} cannot exceed the remaining custody balance {1}.").format(
					flt(self.returned_amount), flt(balance_before - self.custody_consumed)
				)
			)

	def validate_conditional_accounts(self):
		if flt(self.total_personal) > 0:
			if not self.employee_payable_account:
				self.employee_payable_account = get_default_account(self.company, "employee_payable_account")
			if not self.employee_payable_account:
				frappe.throw(
					_("Employee Payable Account is mandatory when employee personal funding is used. Configure it in Custody Settings.")
				)
			validate_employee_payable_account(self.employee_payable_account, self.company)
		if flt(self.returned_amount) > 0:
			if not self.return_to_account:
				self.return_to_account = get_default_account(self.company, "return_to_account")
			if not self.return_to_account:
				frappe.throw(
					_("Return To Account is mandatory when returning cash. Configure it in Custody Settings.")
				)
			validate_payment_account(self.return_to_account, self.company)

	# ------------------------------------------------------------------
	# Accounting
	# ------------------------------------------------------------------

	def _create_settlement_journal_entry(self):
		posting_date = getdate(self.posting_date)
		custody = frappe.get_doc("Custody", self.custody)
		rows = []

		for item in self.get("items"):
			party_type = item.party_type
			party = item.party
			if party_type == "Employee" and not party:
				party = custody.employee
			if not party_type:
				# ERPNext requires a Party on every Receivable/Payable JE line.
				# A referenced document uses its own party; otherwise the funds
				# are owed by/owed to the custody employee.
				if item.reference_doctype and item.reference_name:
					meta = get_reference_meta(item.reference_doctype)
					party_type = meta["party_type"]
					party = frappe.db.get_value(item.reference_doctype, item.reference_name, meta["party_field"])
				else:
					party_type = "Employee"
					party = custody.employee
			row = party_line(item.account, party_type, party, self.company, posting_date, "debit", item.debit,
				cost_center=item.cost_center, project=item.project)
			if item.reference_doctype and item.reference_name:
				row["reference_type"] = item.reference_doctype
				row["reference_name"] = item.reference_name
			rows.append(row)

		# Cr Custody account for the custody-consumed portion (with Employee party)
		if flt(self.custody_consumed) > 0:
			rows.append(
				party_line(custody.custody_account, "Employee", custody.employee, self.company, posting_date, "credit", self.custody_consumed)
			)

		# Cr Employee Payable for the employee personal-funding portion
		if flt(self.total_personal) > 0:
			rows.append(
				party_line(self.employee_payable_account, "Employee", custody.employee, self.company, posting_date, "credit", self.total_personal)
			)

		# Cash return: Dr return account / Cr Custody account
		if flt(self.returned_amount) > 0:
			rows.append(
				party_line(self.return_to_account, None, None, self.company, posting_date, "debit", self.returned_amount)
			)
			rows.append(
				party_line(custody.custody_account, "Employee", custody.employee, self.company, posting_date, "credit", self.returned_amount)
			)

		remark = _("Custody settlement {0} for {1}").format(self.name, self.custody)
		self.db_set("journal_entry", submit_journal_entry(self.company, posting_date, rows, self, remark))

	# ------------------------------------------------------------------
	# Custody linkage
	# ------------------------------------------------------------------

	def add_history_to_custody(self):
		custody = frappe.get_doc("Custody", self.custody)
		custody.add_settlement_history(self)
		custody.update_custody_status()

	def remove_history_from_custody(self):
		custody = frappe.get_doc("Custody", self.custody)
		custody.remove_settlement_history(self.name)

	def update_custody_status(self):
		frappe.get_doc("Custody", self.custody).update_custody_status()

	def _cancel_journal_entry(self):
		if not self.journal_entry:
			return
		je = frappe.get_doc("Journal Entry", self.journal_entry)
		if je.docstatus == 1:
			je.cancel()
		self.db_set("journal_entry", "")

	# ------------------------------------------------------------------
	# UI helpers
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def get_reference_outstanding(self, reference_doctype, reference_name):
		if not reference_doctype or not reference_name:
			return None
		try:
			return _get_ref_outstanding(reference_doctype, reference_name)
		except Exception:
			return None
